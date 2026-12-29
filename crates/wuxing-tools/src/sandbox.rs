//! 沙箱策略（镜像 Python `wuxing/sandbox.py`：portable 原生档 + 外置容器档）。
//! 策略行字节稳定（KV cache 友好）；容器模板校验/渲染/哈希与 Python 逐字一致。

pub const INTEGRITY_NATIVE: &str = "partial";
pub const INTEGRITY_CONTAINER: &str = "container";
pub const NETWORK_POLICY: &str = "allowed";
pub const NETWORK_POLICY_CONTAINER: &str = "runtime-controlled";
pub const MODES: [&str; 2] = ["native", "container"];

pub fn validate_container_template(template: &str) -> Result<(), String> {
    if template.trim().is_empty() {
        return Err("容器模板为空".to_string());
    }
    if !template.contains("{workdir}") {
        return Err("容器模板缺 {workdir} 占位符".to_string());
    }
    if !template.contains("{cmd}") && !template.contains("{cmd_b64}") {
        return Err("容器模板需含 {cmd} 或 {cmd_b64} 占位符（推荐 {cmd_b64}）".to_string());
    }
    Ok(())
}

pub fn render_container_command(
    template: &str,
    workdir: &str,
    command: &str,
) -> Result<String, String> {
    validate_container_template(template)?;
    let b64 = b64_encode(command.as_bytes());
    Ok(template
        .replace("{workdir}", workdir)
        .replace("{cmd_b64}", &b64)
        .replace("{cmd}", command))
}

pub fn template_hash(template: &str) -> String {
    sha256_hex(template)[..12].to_string()
}

pub fn policy_line(enabled: bool, workdir: &str, mode: &str, template: &str) -> String {
    if mode == "container" {
        return format!(
            "sandbox: on (mode: container, integrity: {INTEGRITY_CONTAINER}, template: {}, network: {NETWORK_POLICY_CONTAINER}, workdir: {workdir})",
            template_hash(template)
        );
    }
    if !enabled {
        return "sandbox: off".to_string();
    }
    format!(
        "sandbox: on (integrity: {INTEGRITY_NATIVE}, network: {NETWORK_POLICY}, workdir: {workdir})"
    )
}

pub fn describe(enabled: bool, mode: &str) -> String {
    if mode == "container" {
        return "沙箱: 外置容器档——bash 执行路由到用户容器运行时（模板自定义；失败可见不回退）"
            .to_string();
    }
    if !enabled {
        return "沙箱: 关闭——继承本机环境".to_string();
    }
    "沙箱: 开启——工作目录限定工作区 + 敏感环境变量剥离（网络允许；完整性 partial）".to_string()
}

pub fn sha256_hex(data: &str) -> String {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];
    let bytes = data.as_bytes();
    let mut msg = bytes.to_vec();
    let bit_len = (bytes.len() as u64).wrapping_mul(8);
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());
    for chunk in msg.chunks(64) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[4 * i],
                chunk[4 * i + 1],
                chunk[4 * i + 2],
                chunk[4 * i + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = hh
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
        h[5] = h[5].wrapping_add(f);
        h[6] = h[6].wrapping_add(g);
        h[7] = h[7].wrapping_add(hh);
    }
    h.iter().map(|x| format!("{:08x}", x)).collect()
}

pub fn b64_encode(data: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::new();
    for chunk in data.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = *chunk.get(1).unwrap_or(&0) as u32;
        let b2 = *chunk.get(2).unwrap_or(&0) as u32;
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((n >> 18) & 63) as usize] as char);
        out.push(TABLE[((n >> 12) & 63) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[((n >> 6) & 63) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(n & 63) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn policy_lines_match_python() {
        assert_eq!(
            policy_line(true, "C:/ws", "native", ""),
            "sandbox: on (integrity: partial, network: allowed, workdir: C:/ws)"
        );
        assert_eq!(policy_line(false, "C:/ws", "native", ""), "sandbox: off");
        let t = "docker run --network none -v {workdir}:/ws {cmd_b64}";
        assert_eq!(
            policy_line(true, "C:/ws", "container", t),
            "sandbox: on (mode: container, integrity: container, template: a71a4550609a, network: runtime-controlled, workdir: C:/ws)"
        );
        assert_eq!(template_hash(t), "a71a4550609a");
    }

    #[test]
    fn describe_variants() {
        assert_eq!(
            describe(true, "native"),
            "沙箱: 开启——工作目录限定工作区 + 敏感环境变量剥离（网络允许；完整性 partial）"
        );
        assert_eq!(describe(false, "native"), "沙箱: 关闭——继承本机环境");
        assert_eq!(
            describe(true, "container"),
            "沙箱: 外置容器档——bash 执行路由到用户容器运行时（模板自定义；失败可见不回退）"
        );
    }

    #[test]
    fn template_validation_and_render() {
        assert_eq!(
            validate_container_template(""),
            Err("容器模板为空".to_string())
        );
        assert_eq!(
            validate_container_template("docker run {cmd_b64}"),
            Err("容器模板缺 {workdir} 占位符".to_string())
        );
        assert_eq!(
            validate_container_template("docker run {workdir}"),
            Err("容器模板需含 {cmd} 或 {cmd_b64} 占位符（推荐 {cmd_b64}）".to_string())
        );
        let out = render_container_command("echo {workdir} {cmd_b64} {cmd}", "C:/ws", "echo hi")
            .unwrap();
        assert_eq!(out, "echo C:/ws ZWNobyBoaQ== echo hi");
    }

    #[test]
    fn sha256_and_base64_known_vectors() {
        assert_eq!(sha256_hex("").get(..16).unwrap(), "e3b0c44298fc1c14");
        assert_eq!(sha256_hex("abc").get(..16).unwrap(), "ba7816bf8f01cfea");
        assert_eq!(b64_encode(b""), "");
        assert_eq!(b64_encode(b"f"), "Zg==");
        assert_eq!(b64_encode(b"fo"), "Zm8=");
        assert_eq!(b64_encode(b"foo"), "Zm9v");
        assert_eq!(b64_encode("中文".as_bytes()), "5Lit5paH");
    }
}
