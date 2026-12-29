//! fixture 构建辅助：core wasm（含 component-type 元数据）→ WASM 组件。
fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() != 3 {
        eprintln!("usage: componentize <core.wasm> <out.wasm>");
        std::process::exit(2);
    }
    let core = match std::fs::read(&args[1]) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("read {}: {e}", args[1]);
            std::process::exit(1);
        }
    };
    let bytes = wit_component::ComponentEncoder::default()
        .module(&core)
        .expect("wit-component module")
        .validate(true)
        .encode()
        .expect("wit-component encode");
    std::fs::write(&args[2], &bytes).expect("write component");
    println!("{} -> {} ({} bytes)", args[1], args[2], bytes.len());
}
