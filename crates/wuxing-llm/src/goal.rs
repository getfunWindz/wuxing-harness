//! `completion.requested_goal` 的 extensions 子集（mock execute 分支用）。
//!
//! 镜像 `wuxing/completion.py`：`_EXPLICIT_EXT_RE`（点号显式扩展名）/`_BARE_EXT_RE`
//! （大写裸扩展名）/`_KEYWORD_EXTS`（关键词表）。`paths` 抽取（`contracts.extract_requested_paths`）
//! 与 `since`/`task` 字段属 Phase 4 完成门（本模块只产出 extensions；路径中的扩展名已被显式规则覆盖）。

/// 显式点号扩展名（顺序与 Python 正则 alternation 一致：`html?`→htm/html、`jpe?g`→jpg/jpeg）。
const EXPLICIT_EXTS: &[&str] = &[
    "mp4", "mov", "m4v", "webm", "mkv", "avi", "md", "markdown", "pdf", "docx", "pptx", "xlsx",
    "csv", "tsv", "json", "txt", "srt", "html", "htm", "css", "js", "ts", "tsx", "jsx", "vue",
    "py", "go", "rs", "java", "cpp", "c", "h", "png", "jpg", "jpeg", "svg", "gif", "webp", "mp3",
    "wav", "m4a", "flac", "ogg", "zip", "tar", "gz", "7z",
];

/// 裸扩展名（`_BARE_EXT_RE`）。
const BARE_EXTS: [&str; 17] = [
    "MP4", "MOV", "WEBM", "PDF", "PPTX", "DOCX", "XLSX", "CSV", "JSON", "HTML", "PNG", "JPG",
    "JPEG", "SVG", "MP3", "WAV", "SRT",
];

/// 关键词 → 扩展名（`_KEYWORD_EXTS`）。
const KEYWORD_EXTS: [(&[&str], &[&str]); 8] = [
    (
        &["宣传视频", "宣传片", "短视频", "视频", "影片", "video"],
        &["mp4"],
    ),
    (
        &["网站", "网页", "页面", "web site", "website"],
        &["html"],
    ),
    (&["报告", "文档", "说明书", "readme"], &["md"]),
    (&["演示", "幻灯片", "ppt", "deck"], &["pptx"]),
    (&["表格", "excel", "xlsx"], &["xlsx", "csv"]),
    (&["图片", "海报", "封面"], &["png", "jpg"]),
    (&["音频", "音乐", "配乐"], &["mp3", "wav", "m4a"]),
    (&["字幕"], &["srt"]),
];

fn push_unique(exts: &mut Vec<String>, ext: &str) {
    let e = ext.to_lowercase();
    if !e.is_empty() && !exts.iter().any(|x| x == &e) {
        exts.push(e);
    }
}

fn is_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// 镜像 `completion.requested_goal(task)[\"extensions\"]`（保序去重）。
pub fn requested_goal_extensions(text: &str) -> Vec<String> {
    let mut exts: Vec<String> = Vec::new();
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();

    // 1) 显式点号扩展名：\.(alts)\b（IGNORECASE）
    let mut i = 0;
    while i < n {
        if chars[i] == '.' {
            let rest: String = chars[i + 1..].iter().take(12).collect();
            let lower = rest.to_lowercase();
            let rest_lower: Vec<char> = lower.chars().collect();
            let mut matched = false;
            for cand in EXPLICIT_EXTS {
                let cl: Vec<char> = cand.chars().collect();
                if rest_lower.len() >= cl.len() && rest_lower[..cl.len()] == cl[..] {
                    // 检查 \b：下一字符不是 word char（或已到结尾）
                    let next_idx = i + 1 + cl.len();
                    let boundary = next_idx >= n || !is_word_char(chars[next_idx]);
                    if boundary {
                        push_unique(&mut exts, cand);
                        matched = true;
                        break;
                    }
                }
            }
            let _ = matched;
        }
        i += 1;
    }

    // 2) 裸扩展名（大写，前后非 ASCII alnum：`(?<![A-Za-z0-9])...(?![A-Za-z0-9])`）
    let ascii_alnum = |c: char| c.is_ascii_alphanumeric();
    for (idx, _) in chars.iter().enumerate() {
        if idx > 0 && ascii_alnum(chars[idx - 1]) {
            continue;
        }
        for cand in BARE_EXTS {
            let cl: Vec<char> = cand.chars().collect();
            if idx + cl.len() <= n {
                let window: String = chars[idx..idx + cl.len()].iter().collect();
                if window.eq_ignore_ascii_case(cand) {
                    let after = idx + cl.len();
                    if after >= n || !ascii_alnum(chars[after]) {
                        push_unique(&mut exts, cand);
                    }
                }
            }
        }
    }

    // 3) 关键词表（小写子串）
    let low = text.to_lowercase();
    for (words, mapped) in KEYWORD_EXTS {
        if words.iter().any(|w| low.contains(&w.to_lowercase())) {
            for ext in mapped {
                push_unique(&mut exts, ext);
            }
        }
    }
    exts
}
