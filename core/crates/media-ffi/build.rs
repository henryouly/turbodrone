fn main() {
    println!("cargo:rerun-if-changed=c/hevc_decoder.h");
    println!("cargo:rerun-if-changed=c/hevc_decoder.c");

    let avcodec = pkg_config::Config::new()
        .probe("libavcodec")
        .expect("libavcodec-dev must be installed (apt install libavcodec-dev)");
    let swscale = pkg_config::Config::new()
        .probe("libswscale")
        .expect("libswscale-dev must be installed (apt install libswscale-dev)");
    let avutil = pkg_config::Config::new()
        .probe("libavutil")
        .expect("libavutil-dev must be installed (apt install libavutil-dev)");

    let mut build = cc::Build::new();
    build.file("c/hevc_decoder.c").include("c");
    for path in avcodec
        .include_paths
        .iter()
        .chain(swscale.include_paths.iter())
        .chain(avutil.include_paths.iter())
    {
        build.include(path);
    }
    build.compile("media_ffi_hevc");
}
