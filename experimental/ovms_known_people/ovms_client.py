"""Shared low-latency KServe v2 binary REST client for OpenVINO Model Server (OVMS).

Supports both single-output and multi-output models (e.g., SCRFD-500MF with 9 FPN outputs)
using the KServe v2 binary data extension over HTTP (:8000).
"""

from __future__ import annotations

import json
from typing import Sequence

import numpy as np
import requests

_DTYPE_MAP = {
    "FP32": np.float32,
    "FP16": np.float16,
    "INT32": np.int32,
    "INT64": np.int64,
    "UINT8": np.uint8,
    "INT8": np.int8,
    "BOOL": np.bool_,
}


class OvmsBinaryClient:
    """Reusable HTTP session for KServe v2 binary inference against OVMS."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        rest_port: int = 8000,
        timeout: float = 15.0,
    ) -> None:
        self.host = host
        self.rest_port = rest_port
        self.timeout = timeout
        self.base_url = f"http://{host}:{rest_port}"
        self._session = requests.Session()
        self._metadata_cache: dict[str, dict] = {}

    def is_live(self) -> bool:
        try:
            resp = self._session.get(f"{self.base_url}/v2/health/live", timeout=self.timeout)
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def is_ready(self) -> bool:
        try:
            resp = self._session.get(f"{self.base_url}/v2/health/ready", timeout=self.timeout)
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def is_model_ready(self, model_name: str) -> bool:
        try:
            resp = self._session.get(
                f"{self.base_url}/v2/models/{model_name}/ready", timeout=self.timeout
            )
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def get_model_metadata(self, model_name: str, refresh: bool = False) -> dict:
        if not refresh and model_name in self._metadata_cache:
            return self._metadata_cache[model_name]
        resp = self._session.get(
            f"{self.base_url}/v2/models/{model_name}", timeout=self.timeout
        )
        resp.raise_for_status()
        meta = resp.json()
        self._metadata_cache[model_name] = meta
        return meta

    def infer(
        self,
        model_name: str,
        tensor: np.ndarray,
        input_name: str | None = None,
        output_names: Sequence[str] | None = None,
    ) -> dict[str, np.ndarray]:
        """Run binary KServe v2 inference and return {output_name: np.ndarray}."""
        meta = self.get_model_metadata(model_name)
        in_name = input_name or meta["inputs"][0]["name"]
        out_names = list(output_names) if output_names else [o["name"] for o in meta["outputs"]]

        arr = np.ascontiguousarray(tensor, dtype=np.float32)
        raw_bytes = arr.tobytes()

        header = {
            "inputs": [
                {
                    "name": in_name,
                    "shape": list(arr.shape),
                    "datatype": "FP32",
                    "parameters": {"binary_data_size": len(raw_bytes)},
                }
            ],
            "outputs": [
                {"name": name, "parameters": {"binary_data": True}}
                for name in out_names
            ],
        }
        header_bytes = json.dumps(header).encode("utf-8")
        resp = self._session.post(
            f"{self.base_url}/v2/models/{model_name}/infer",
            data=header_bytes + raw_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "Inference-Header-Content-Length": str(len(header_bytes)),
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()

        header_len_str = resp.headers.get("Inference-Header-Content-Length")
        if header_len_str is None:
            body = resp.json()
            return {
                out["name"]: np.asarray(
                    out["data"], dtype=_DTYPE_MAP.get(out["datatype"], np.float32)
                ).reshape(out["shape"])
                for out in body["outputs"]
            }

        header_len = int(header_len_str)
        resp_meta = json.loads(resp.content[:header_len].decode("utf-8"))
        buf = memoryview(resp.content)[header_len:]

        results: dict[str, np.ndarray] = {}
        offset = 0
        for out in resp_meta["outputs"]:
            dtype = _DTYPE_MAP.get(out["datatype"], np.float32)
            shape = out["shape"]
            if "data" in out:
                results[out["name"]] = np.asarray(out["data"], dtype=dtype).reshape(shape)
                continue
            params = out.get("parameters") or {}
            byte_len = int(
                params.get("binary_data_size", int(np.prod(shape)) * np.dtype(dtype).itemsize)
            )
            chunk = buf[offset : offset + byte_len]
            offset += byte_len
            results[out["name"]] = np.frombuffer(chunk, dtype=dtype).reshape(shape).copy()

        return results
