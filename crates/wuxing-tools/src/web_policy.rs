//! Web 网络策略（镜像 Python `wuxing/web_policy.py`）：
//! 域名 allow/deny · 私网判定 · scheme 白名单 · DNS 解析复检（fail-closed）。
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

pub fn normalize_host(host: &str) -> String {
    host.trim().to_lowercase().trim_end_matches('.').to_string()
}

fn ipv4_blocked(ip: Ipv4Addr) -> bool {
    let o = ip.octets();
    let (a, b, c) = (o[0], o[1], o[2]);
    if a == 0 || a == 10 || a == 127 {
        return true;
    }
    if a == 169 && b == 254 {
        return true;
    }
    if a == 172 && (16..=31).contains(&b) {
        return true;
    }
    if a == 192 && b == 0 && c == 0 {
        return true;
    }
    if a == 192 && b == 0 && c == 2 {
        return true;
    }
    if a == 192 && b == 168 {
        return true;
    }
    if a == 198 && (b == 18 || b == 19) {
        return true;
    }
    if a == 198 && b == 51 && c == 100 {
        return true;
    }
    if a == 203 && b == 0 && c == 113 {
        return true;
    }
    a >= 224
}

fn ipv6_blocked(ip: Ipv6Addr) -> bool {
    let segs = ip.segments();
    if segs == [0, 0, 0, 0, 0, 0, 0, 1] || segs == [0; 8] {
        return true;
    }
    // IPv4-mapped ::ffff:a.b.c.d
    if segs[..5].iter().all(|s| *s == 0) && segs[5] == 0xffff {
        let o = [
            (segs[6] >> 8) as u8,
            (segs[6] & 0xff) as u8,
            (segs[7] >> 8) as u8,
            (segs[7] & 0xff) as u8,
        ];
        return ipv4_blocked(Ipv4Addr::new(o[0], o[1], o[2], o[3]));
    }
    if (segs[0] & 0xff00) == 0xff00 {
        return true; // ff00::/8 multicast
    }
    if (segs[0] & 0xffc0) == 0xfe80 {
        return true; // fe80::/10 link-local
    }
    if (segs[0] & 0xfe00) == 0xfc00 {
        return true; // fc00::/7 unique local
    }
    false
}

fn ip_blocked(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => ipv4_blocked(v4),
        IpAddr::V6(v6) => ipv6_blocked(v6),
    }
}

pub fn is_private_host(host: &str) -> bool {
    let h = normalize_host(host);
    if h.is_empty() {
        return true;
    }
    if let Ok(ip) = h.parse::<IpAddr>() {
        return ip_blocked(ip);
    }
    h == "localhost" || h.ends_with(".localhost")
}

pub fn host_allowed(host: &str, allow: &[String], deny: &[String]) -> bool {
    let h = normalize_host(host);
    let deny_set: Vec<String> = deny
        .iter()
        .map(|d| normalize_host(d))
        .filter(|d| !d.is_empty())
        .collect();
    let allow_set: Vec<String> = allow
        .iter()
        .map(|a| normalize_host(a))
        .filter(|a| !a.is_empty())
        .collect();
    let match_entry = |entry: &str| h == entry || h.ends_with(&format!(".{entry}"));
    if deny_set.iter().any(|d| match_entry(d)) {
        return false;
    }
    if !allow_set.is_empty() {
        return allow_set.iter().any(|a| match_entry(a));
    }
    true
}

fn split_url(raw: &str) -> (String, String) {
    let (scheme, rest) = match raw.find(':') {
        Some(idx)
            if idx > 0
                && raw[..idx].chars().next().map(|c| c.is_ascii_alphabetic()).unwrap_or(false)
                && raw[..idx]
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || c == '+' || c == '-' || c == '.') =>
        {
            (raw[..idx].to_lowercase(), &raw[idx + 1..])
        }
        _ => (String::new(), raw),
    };
    let host = if let Some(r) = rest.strip_prefix("//") {
        let end = r.find(['/', '?', '#']).unwrap_or(r.len());
        let auth = &r[..end];
        let auth = match auth.rfind('@') {
            Some(i) => &auth[i + 1..],
            None => auth,
        };
        let host = if auth.starts_with('[') {
            match auth.find(']') {
                Some(j) => auth[1..j].to_string(),
                None => auth.to_string(),
            }
        } else {
            match auth.find(':') {
                Some(i) => auth[..i].to_string(),
                None => auth.to_string(),
            }
        };
        host.to_lowercase()
    } else {
        String::new()
    };
    (scheme, host)
}

pub fn check_url(url: &str, allow: &[String], deny: &[String]) -> Result<(), String> {
    let raw = url.trim();
    if raw.is_empty() {
        return Err("empty url".to_string());
    }
    let (scheme, host) = split_url(raw);
    if scheme != "http" && scheme != "https" {
        let shown = if scheme.is_empty() {
            "(none)".to_string()
        } else {
            scheme
        };
        return Err(format!("scheme not allowed: {shown}"));
    }
    if host.is_empty() {
        return Err("missing host".to_string());
    }
    if is_private_host(&host) {
        return Err(format!("private/loopback host rejected: {host}"));
    }
    if !host_allowed(&host, allow, deny) {
        return Err(format!("domain not allowed: {host}"));
    }
    Ok(())
}

pub fn resolve_private(host: &str) -> bool {
    let h = normalize_host(host);
    if is_private_host(&h) {
        return true;
    }
    use std::net::ToSocketAddrs;
    let infos = match (h.as_str(), 0u16).to_socket_addrs() {
        Ok(it) => it,
        Err(_) => return true,
    };
    for addr in infos {
        if ip_blocked(addr.ip()) {
            return true;
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(items: &[&str]) -> Vec<String> {
        items.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn private_host_literals_and_names() {
        for h in [
            "127.0.0.1",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "localhost",
            "foo.localhost",
            "",
            "::1",
            "fe80::1",
            "224.0.0.1",
            "0.0.0.0",
            "240.0.0.1",
            "192.0.2.1",
        ] {
            assert!(is_private_host(h), "h={h}");
        }
        for h in ["8.8.8.8", "example.com", "EXAMPLE.COM."] {
            assert!(!is_private_host(h), "h={h}");
        }
    }

    #[test]
    fn host_allowed_deny_first_suffix_and_allowlist() {
        assert!(!host_allowed("evil.com", &[], &s(&["evil.com"])));
        assert!(!host_allowed("a.evil.com", &[], &s(&["evil.com"])));
        assert!(!host_allowed("evil.com", &[], &s(&["EVIL.com."])));
        assert!(host_allowed("notevil.com", &[], &s(&["evil.com"])));
        assert!(host_allowed("python.org", &s(&["python.org"]), &[]));
        assert!(host_allowed("docs.python.org", &s(&["python.org"]), &[]));
        assert!(!host_allowed("notpython.org", &s(&["python.org"]), &[]));
        assert!(host_allowed("anything.example", &[], &[]));
    }

    #[test]
    fn check_url_messages_match_python() {
        let none: Vec<String> = Vec::new();
        assert_eq!(check_url("", &none, &none), Err("empty url".to_string()));
        assert_eq!(
            check_url("ftp://x/y", &none, &none),
            Err("scheme not allowed: ftp".to_string())
        );
        assert_eq!(
            check_url("https:///x", &none, &none),
            Err("missing host".to_string())
        );
        assert_eq!(
            check_url("http://127.0.0.1/", &none, &none),
            Err("private/loopback host rejected: 127.0.0.1".to_string())
        );
        assert_eq!(
            check_url("http://localhost:8000/a", &none, &none),
            Err("private/loopback host rejected: localhost".to_string())
        );
        assert_eq!(
            check_url("https://evil.com/x", &none, &s(&["evil.com"])),
            Err("domain not allowed: evil.com".to_string())
        );
        assert_eq!(
            check_url("https://a.evil.com/x", &none, &s(&["evil.com"])),
            Err("domain not allowed: a.evil.com".to_string())
        );
        assert_eq!(
            check_url("https://notpython.org/x", &s(&["python.org"]), &none),
            Err("domain not allowed: notpython.org".to_string())
        );
        assert_eq!(check_url("https://example.com/x", &none, &none), Ok(()));
        assert_eq!(
            check_url("https://user:pw@example.com:8443/x?y=1", &none, &none),
            Ok(())
        );
        assert_eq!(check_url("HTTPS://EXAMPLE.COM/", &none, &none), Ok(()));
        assert_eq!(
            check_url("https://python.org/x", &s(&["python.org"]), &none),
            Ok(())
        );
    }

    #[test]
    fn resolve_private_short_circuit_and_dns_fail_closed() {
        assert!(resolve_private("localhost"));
        assert!(resolve_private("127.0.0.1"));
        assert!(resolve_private("nonexistent-wuxing-test.invalid"));
    }
}
