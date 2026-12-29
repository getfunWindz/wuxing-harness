//! WIT 契约守卫：解析 `wit/wuxing-extension.wit` 并断言 package / 接口 / 函数 / world
//! 与 `wuxing_ext` 常量一致（B4 契约定稿）。
use std::path::PathBuf;

use wit_parser::{Resolve, Type, TypeDefKind, WorldKey};
use wuxing_ext::{API_VERSION, CAP_IMPORTS, HOST_INTERFACES_ALWAYS, WIT_PACKAGE};

fn resolve_wit() -> Resolve {
    let mut r = Resolve::new();
    let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("wit");
    r.push_path(dir).expect("WIT 解析失败");
    r
}

fn package(r: &Resolve) -> &wit_parser::Package {
    let (id, _) = r
        .packages
        .iter()
        .find(|(_, p)| p.name.namespace == "wuxing" && p.name.name == "extension")
        .expect("package wuxing:extension 不存在");
    &r.packages[id]
}

fn world<'a>(r: &'a Resolve, pkg: &wit_parser::Package, name: &str) -> &'a wit_parser::World {
    let id = *pkg.worlds.get(name).unwrap_or_else(|| panic!("world {name} 不存在"));
    &r.worlds[id]
}

fn key_name(r: &Resolve, k: &WorldKey) -> String {
    match k {
        WorldKey::Name(n) => n.clone(),
        WorldKey::Interface(id) => r.interfaces[*id]
            .name
            .clone()
            .unwrap_or_else(|| "<anonymous>".to_string()),
    }
}

fn world_imports(r: &Resolve, w: &wit_parser::World) -> Vec<String> {
    let mut v: Vec<String> = w.imports.keys().map(|k| key_name(r, k)).collect();
    v.sort();
    v
}

fn world_exports(r: &Resolve, w: &wit_parser::World) -> Vec<String> {
    let mut v: Vec<String> = w.exports.keys().map(|k| key_name(r, k)).collect();
    v.sort();
    v
}

#[test]
fn package_name_and_version_pin() {
    let r = resolve_wit();
    let pkg = package(&r);
    assert_eq!(pkg.name.to_string(), WIT_PACKAGE);
    assert!(API_VERSION.starts_with("wuxing:extension@1"));
}

#[test]
fn interfaces_match_contract() {
    let r = resolve_wit();
    let pkg = package(&r);
    let mut names: Vec<&str> = pkg.interfaces.keys().map(String::as_str).collect();
    names.sort();
    assert_eq!(
        names,
        vec!["clock", "env-read", "exec", "fs-read", "fs-write", "guest", "http", "log"]
    );
}

#[test]
fn interface_ids_match_constants() {
    let r = resolve_wit();
    let pkg = package(&r);
    for (iface, expected) in [
        ("log", HOST_INTERFACES_ALWAYS[0]),
        ("clock", HOST_INTERFACES_ALWAYS[1]),
    ] {
        let id = *pkg.interfaces.get(iface).unwrap();
        assert_eq!(r.id_of(id).as_deref(), Some(expected), "{iface}");
    }
    for (cap, iface, expected) in [
        ("fs.read", "fs-read", CAP_IMPORTS[0].1),
        ("fs.write", "fs-write", CAP_IMPORTS[1].1),
        ("net.http", "http", CAP_IMPORTS[2].1),
        ("exec", "exec", CAP_IMPORTS[3].1),
        ("env.read", "env-read", CAP_IMPORTS[4].1),
    ] {
        assert_eq!(CAP_IMPORTS.iter().find(|(c, _)| *c == cap).unwrap().1, expected);
        let id = *pkg.interfaces.get(iface).unwrap_or_else(|| panic!("{iface} 缺失"));
        assert_eq!(r.id_of(id).as_deref(), Some(expected), "{iface}");
    }
}

#[test]
fn guest_export_surface() {
    let r = resolve_wit();
    let pkg = package(&r);
    let id = *pkg.interfaces.get("guest").expect("guest 接口缺失");
    let iface = &r.interfaces[id];
    let mut fns: Vec<&str> = iface.functions.keys().map(String::as_str).collect();
    fns.sort();
    assert_eq!(fns, vec!["api-version", "dispatch", "register"]);

    // register() -> result<string, string>
    let reg = &iface.functions["register"];
    assert!(reg.params.is_empty());
    assert_eq!(
        result_of(&r, reg),
        Some((Some(Type::String), Some(Type::String)))
    );

    // dispatch(op, payload) -> result<string, string>；op 是 5 变体枚举
    let disp = &iface.functions["dispatch"];
    assert_eq!(disp.params.len(), 2);
    assert_eq!(disp.params[0].name, "op");
    assert_eq!(disp.params[1].name, "payload");
    assert_eq!(disp.params[1].ty, Type::String);
    let op_cases = enum_cases(&r, iface, &disp.params[0].ty);
    assert_eq!(
        op_cases,
        Some(vec![
            "tool-execute".to_string(),
            "event-hook".to_string(),
            "tool-call".to_string(),
            "user-prompt-submit".to_string(),
            "command-run".to_string(),
        ])
    );

    // api-version() -> string
    let ver = &iface.functions["api-version"];
    assert!(ver.params.is_empty());
    assert_eq!(ver.result, Some(Type::String));
}

fn result_of(r: &Resolve, f: &wit_parser::Function) -> Option<(Option<Type>, Option<Type>)> {
    match &f.result {
        Some(Type::Id(id)) => match &r.types[*id].kind {
            TypeDefKind::Result(res) => Some((res.ok.clone(), res.err.clone())),
            _ => None,
        },
        _ => None,
    }
}

fn enum_cases(r: &Resolve, _iface: &wit_parser::Interface, ty: &Type) -> Option<Vec<String>> {
    match ty {
        Type::Id(id) => match &r.types[*id].kind {
            TypeDefKind::Enum(en) => Some(en.cases.iter().map(|c| c.name.clone()).collect()),
            _ => None,
        },
        _ => None,
    }
}

#[test]
fn host_world_imports_all_capabilities() {
    let r = resolve_wit();
    let pkg = package(&r);
    let wd = world(&r, pkg, "extension-host");
    assert_eq!(
        world_imports(&r, wd),
        vec![
            "clock".to_string(),
            "env-read".to_string(),
            "exec".to_string(),
            "fs-read".to_string(),
            "fs-write".to_string(),
            "http".to_string(),
            "log".to_string()
        ]
    );
    assert_eq!(world_exports(&r, wd), vec!["guest".to_string()]);
}

#[test]
fn worlds_imports_and_exports() {
    let r = resolve_wit();
    let pkg = package(&r);

    let base = world(&r, pkg, "extension");
    assert_eq!(world_imports(&r, base), vec!["clock".to_string(), "log".to_string()]);
    assert_eq!(world_exports(&r, base), vec!["guest".to_string()]);

    for (w, iface) in [
        ("extension-fs-read", "fs-read"),
        ("extension-fs-write", "fs-write"),
        ("extension-http", "http"),
        ("extension-exec", "exec"),
        ("extension-env-read", "env-read"),
    ] {
        let wd = world(&r, pkg, w);
        let imports = world_imports(&r, wd);
        let mut expected = vec!["clock".to_string(), "log".to_string(), iface.to_string()];
        expected.sort();
        assert_eq!(imports, expected, "{w}");
        assert_eq!(world_exports(&r, wd), vec!["guest".to_string()], "{w}");
    }
}
