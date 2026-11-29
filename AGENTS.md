# TurboDrone Agent Guidelines

## Remote Inference Server Safety (`192.168.20.210` / OVMS)

- **Backup before mutating**: Always create a backup copy of any remote config file (e.g., `/root/model-server/models/config.json`) before overwriting it.
- **Non-destructive model deploys**: Never overwrite or delete existing live model versions unless explicitly instructed. Deploy as a new numeric version directory (`<model>/<next_ver>/`) or a separate model name.
- **Atomic multi-file uploads**: For multi-file models (e.g., OpenVINO `.xml` + `.bin`), upload to a staging directory first and atomically `mv` into `/root/model-server/models/<model>/<ver>` so OVMS's 1-second poller never reads partial files.
- **Target GPU & protect disk**: Keep `target_device: GPU` on `192.168.20.210` (Intel UHD Graphics 600) rather than falling back to CPU. Check `df -h` before pulling images or installing tools on the server (~4.6 GB free); run model conversion locally instead.
