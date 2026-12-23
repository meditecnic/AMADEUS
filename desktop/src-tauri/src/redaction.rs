const SENSITIVE_KEYS: &[&str] = &[
    "amadeus_local_api_token",
    "x-amadeus-token",
    "x-goog-api-key",
    "x-api-key",
    "authorization",
    "client_secret",
    "refresh_token",
    "access_token",
    "secret_key",
    "id_token",
    "password",
    "api_key",
    "api-key",
    "apikey",
    "passwd",
    "token",
    "pwd",
];

fn starts_with_ascii_case_insensitive(s: &str, prefix: &str) -> bool {
    s.get(..prefix.len())
        .map_or(false, |head| head.eq_ignore_ascii_case(prefix))
}

fn replace_ascii_case_insensitive(haystack: &str, needle: &str, replacement: &str) -> String {
    if needle.is_empty() || haystack.len() < needle.len() {
        return haystack.to_string();
    }
    let hay_lower = haystack.to_ascii_lowercase();
    let needle_lower = needle.to_ascii_lowercase();
    let mut out = String::with_capacity(haystack.len());
    let mut pos = 0usize;
    while pos <= hay_lower.len() {
        if !hay_lower.is_char_boundary(pos) {
            break;
        }
        let Some(rel) = hay_lower[pos..].find(&needle_lower) else {
            out.push_str(&haystack[pos..]);
            break;
        };
        let match_start = pos + rel;
        let match_end = match_start + needle_lower.len();
        if haystack.is_char_boundary(match_start) && haystack.is_char_boundary(match_end) {
            out.push_str(&haystack[pos..match_start]);
            out.push_str(replacement);
            pos = match_end;
        } else {
            let next = haystack[pos..]
                .chars()
                .next()
                .map(|c| pos + c.len_utf8())
                .unwrap_or(haystack.len());
            out.push_str(&haystack[pos..next]);
            pos = next;
        }
    }
    out
}

fn is_win_path_seg_end(c: char) -> bool {
    matches!(
        c,
        '\\' | '/' | '\r' | '\n' | '"' | '\'' | '`' | '<' | '>' | '|' | ';' | ',' | '?' | '*'
    )
}

fn is_posix_path_seg_end(c: char) -> bool {
    matches!(
        c,
        '/' | '\\'
            | ' '
            | '\t'
            | '\r'
            | '\n'
            | '"'
            | '\''
            | '`'
            | '<'
            | '>'
            | '|'
            | ':'
            | ';'
            | ','
            | ')'
            | ']'
            | '}'
            | '?'
            | '#'
    )
}

fn redact_home_paths(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i].is_ascii_alphabetic() && (i == 0 || !bytes[i - 1].is_ascii_alphanumeric()) {
            let rest = &text[i + 1..];
            let prefix_len = if starts_with_ascii_case_insensitive(rest, ":\\\\users\\\\") {
                Some(10usize)
            } else if starts_with_ascii_case_insensitive(rest, ":\\users\\")
                || starts_with_ascii_case_insensitive(rest, ":/users/")
            {
                Some(8usize)
            } else {
                None
            };
            if let Some(plen) = prefix_len {
                let seg_start = i + 1 + plen;
                let mut rel_end = text.len() - seg_start;
                for (offset, ch) in text[seg_start..].char_indices() {
                    if is_win_path_seg_end(ch) {
                        rel_end = offset;
                        break;
                    }
                }
                let seg = &text[seg_start..seg_start + rel_end];
                if !seg.is_empty() && seg != "<USER>" {
                    out.push_str(&text[i..seg_start]);
                    out.push_str("<USER>");
                    i = seg_start + rel_end;
                    continue;
                }
            }
        }

        if bytes[i] == b'/'
            && (i == 0
                || (!bytes[i - 1].is_ascii_alphanumeric()
                    && bytes[i - 1] != b'_'
                    && bytes[i - 1] != b'-'))
        {
            let rest = &text[i..];
            let prefix_len = if rest.starts_with("/home/") {
                Some(6usize)
            } else if rest.starts_with("/Users/") {
                Some(7usize)
            } else {
                None
            };
            if let Some(plen) = prefix_len {
                let seg_start = i + plen;
                let mut rel_end = text.len() - seg_start;
                for (offset, ch) in text[seg_start..].char_indices() {
                    if is_posix_path_seg_end(ch) {
                        rel_end = offset;
                        break;
                    }
                }
                let seg = &text[seg_start..seg_start + rel_end];
                if !seg.is_empty() && seg != "<USER>" {
                    out.push_str(&text[i..seg_start]);
                    out.push_str("<USER>");
                    i = seg_start + rel_end;
                    continue;
                }
            }
        }

        let ch = text[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

fn redact_bearer_and_userinfo(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    while i < bytes.len() {
        if text[i..].starts_with("://") {
            let mut stop_rel = None;
            let mut at_rel = None;
            for (offset, ch) in text[i + 3..].char_indices() {
                if ch == '@' {
                    at_rel = Some(offset);
                    break;
                }
                if matches!(ch, '/' | '?' | '#' | ' ' | '\t' | '\r' | '\n' | '"' | '\'') {
                    stop_rel = Some(offset);
                    break;
                }
            }
            if let Some(rel) = at_rel {
                let userinfo = &text[i + 3..i + 3 + rel];
                if stop_rel.is_none() && userinfo.contains(':') {
                    out.push_str("://[REDACTED]@");
                    i = i + 3 + rel + 1;
                    continue;
                }
            }
        }

        let at_ident_start =
            i == 0 || (!bytes[i - 1].is_ascii_alphanumeric() && bytes[i - 1] != b'_');
        if at_ident_start && starts_with_ascii_case_insensitive(&text[i..], "bearer") {
            let mut ws_end = i + 6;
            while ws_end < bytes.len() && (bytes[ws_end] == b' ' || bytes[ws_end] == b'\t') {
                ws_end += 1;
            }
            if ws_end > i + 6 {
                let mut tok_end = text.len();
                for (offset, ch) in text[ws_end..].char_indices() {
                    if ch.is_whitespace()
                        || matches!(ch, '"' | '\'' | ',' | ';' | ')' | ']' | '}' | '<' | '>')
                    {
                        tok_end = ws_end + offset;
                        break;
                    }
                }
                let tok = &text[ws_end..tok_end];
                if !tok.is_empty() && !tok.starts_with("[REDACTED") {
                    out.push_str("Bearer [REDACTED]");
                    i = tok_end;
                    continue;
                }
            }
        }

        let ch = text[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

fn redact_prefixed_keys_and_pairs(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    while i < bytes.len() {
        let at_word_start = i == 0
            || (!bytes[i - 1].is_ascii_alphanumeric()
                && bytes[i - 1] != b'_'
                && bytes[i - 1] != b'-');
        let at_ident_start =
            i == 0 || (!bytes[i - 1].is_ascii_alphanumeric() && bytes[i - 1] != b'_');

        if (bytes[i] == b'?' || bytes[i] == b'&')
            && starts_with_ascii_case_insensitive(&text[i + 1..], "key=")
        {
            let val_start = i + 5;
            let mut val_end = text.len();
            for (offset, ch) in text[val_start..].char_indices() {
                if ch.is_whitespace()
                    || matches!(
                        ch,
                        '"' | '\'' | '`' | '<' | '>' | '&' | '#' | ')' | ']' | '}'
                    )
                {
                    val_end = val_start + offset;
                    break;
                }
            }
            let val = &text[val_start..val_end];
            if !val.is_empty() && !val.starts_with("[REDACTED") {
                out.push_str(&text[i..val_start]);
                out.push_str("[REDACTED]");
                i = val_end;
                continue;
            }
        }

        if at_word_start {
            let rest = &text[i..];
            let mut matched_prefixed_end = None;
            for (prefix, min_len) in [
                ("sk-", 8usize),
                ("tvly-", 8),
                ("fc-", 8),
                ("xai-", 8),
                ("AIza", 10),
                ("tp-", 12),
                ("tgp_v1_", 16),
                ("gsk_", 16),
                ("fw_", 16),
                ("csk-", 16),
                ("nvapi-", 16),
                ("pplx-", 16),
                ("vck_", 16),
            ] {
                if rest.starts_with(prefix) {
                    let mut end = i + prefix.len();
                    while end < bytes.len()
                        && (bytes[end].is_ascii_alphanumeric()
                            || bytes[end] == b'_'
                            || bytes[end] == b'-')
                    {
                        end += 1;
                    }
                    if end - (i + prefix.len()) >= min_len {
                        matched_prefixed_end = Some(end);
                        break;
                    }
                }
            }
            if let Some(end) = matched_prefixed_end {
                out.push_str("[REDACTED_KEY]");
                i = end;
                continue;
            }
            if rest.starts_with("ms-") {
                let mut end = i + 3;
                while end < bytes.len() && (bytes[end].is_ascii_hexdigit() || bytes[end] == b'-') {
                    end += 1;
                }
                if end - (i + 3) >= 16 {
                    out.push_str("[REDACTED_KEY]");
                    i = end;
                    continue;
                }
            }
            if rest.starts_with("hf_") {
                let mut end = i + 3;
                while end < bytes.len() && bytes[end].is_ascii_alphanumeric() {
                    end += 1;
                }
                if end - (i + 3) >= 16 {
                    out.push_str("[REDACTED_KEY]");
                    i = end;
                    continue;
                }
            }
            if rest.starts_with("AQ.") {
                let mut end = i + 3;
                while end < bytes.len()
                    && (bytes[end].is_ascii_alphanumeric()
                        || bytes[end] == b'_'
                        || bytes[end] == b'-'
                        || bytes[end] == b'.')
                {
                    end += 1;
                }
                while end > i + 3 && bytes[end - 1] == b'.' {
                    end -= 1;
                }
                if end - (i + 3) >= 10 {
                    out.push_str("[REDACTED_KEY]");
                    i = end;
                    continue;
                }
            }
            if rest.starts_with("bce-v3/") {
                let mut mid = i + 7;
                while mid < bytes.len()
                    && (bytes[mid].is_ascii_alphanumeric()
                        || bytes[mid] == b'_'
                        || bytes[mid] == b'-')
                {
                    mid += 1;
                }
                if mid - (i + 7) >= 10 && mid < bytes.len() && bytes[mid] == b'/' {
                    let mut end = mid + 1;
                    while end < bytes.len() && bytes[end].is_ascii_hexdigit() {
                        end += 1;
                    }
                    if end - (mid + 1) >= 32 {
                        out.push_str("[REDACTED_KEY]");
                        i = end;
                        continue;
                    }
                }
            }
            if rest.starts_with("eyJ") {
                let mut p1 = i + 3;
                while p1 < bytes.len()
                    && (bytes[p1].is_ascii_alphanumeric() || bytes[p1] == b'_' || bytes[p1] == b'-')
                {
                    p1 += 1;
                }
                if p1 - (i + 3) >= 10 && p1 < bytes.len() && bytes[p1] == b'.' {
                    let mut p2 = p1 + 1;
                    while p2 < bytes.len()
                        && (bytes[p2].is_ascii_alphanumeric()
                            || bytes[p2] == b'_'
                            || bytes[p2] == b'-')
                    {
                        p2 += 1;
                    }
                    if p2 - (p1 + 1) >= 10 && p2 < bytes.len() && bytes[p2] == b'.' {
                        let mut p3 = p2 + 1;
                        while p3 < bytes.len()
                            && (bytes[p3].is_ascii_alphanumeric()
                                || bytes[p3] == b'_'
                                || bytes[p3] == b'-')
                        {
                            p3 += 1;
                        }
                        if p3 - (p2 + 1) >= 10 {
                            out.push_str("[REDACTED_KEY]");
                            i = p3;
                            continue;
                        }
                    }
                }
            }
            let mut gh_end = None;
            for prefix in ["github_pat_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_"] {
                if rest.starts_with(prefix) {
                    let mut end = i + prefix.len();
                    while end < bytes.len()
                        && (bytes[end].is_ascii_alphanumeric() || bytes[end] == b'_')
                    {
                        end += 1;
                    }
                    if end - (i + prefix.len()) >= 8 {
                        gh_end = Some(end);
                        break;
                    }
                }
            }
            if let Some(end) = gh_end {
                out.push_str("[REDACTED_KEY]");
                i = end;
                continue;
            }
            // Zhipu GLM / Z.AI key format: 32-hex ID + '.' + 12+ alnum/_/- secret.
            let mut hex32 = i;
            while hex32 < bytes.len() && hex32 - i < 32 && bytes[hex32].is_ascii_hexdigit() {
                hex32 += 1;
            }
            if hex32 - i == 32 && hex32 < bytes.len() && bytes[hex32] == b'.' {
                let mut end = hex32 + 1;
                while end < bytes.len()
                    && (bytes[end].is_ascii_alphanumeric()
                        || bytes[end] == b'_'
                        || bytes[end] == b'-')
                {
                    end += 1;
                }
                if end - (hex32 + 1) >= 12 {
                    out.push_str("[REDACTED_KEY]");
                    i = end;
                    continue;
                }
            }
        }

        if at_ident_start {
            let mut hex_end = i;
            while hex_end < bytes.len() && bytes[hex_end].is_ascii_hexdigit() {
                hex_end += 1;
            }
            if hex_end - i == 64
                && (hex_end == bytes.len()
                    || (!bytes[hex_end].is_ascii_alphanumeric() && bytes[hex_end] != b'_'))
            {
                out.push_str("[REDACTED_TOKEN]");
                i = hex_end;
                continue;
            }

            let mut matched_key: Option<&str> = None;
            for key in SENSITIVE_KEYS {
                if starts_with_ascii_case_insensitive(&text[i..], key) {
                    matched_key = Some(key);
                    break;
                }
            }
            if let Some(key) = matched_key {
                let mut cursor = i + key.len();
                if cursor < bytes.len() && (bytes[cursor] == b'"' || bytes[cursor] == b'\'') {
                    cursor += 1;
                }
                while cursor < bytes.len() && (bytes[cursor] == b' ' || bytes[cursor] == b'\t') {
                    cursor += 1;
                }
                if cursor < bytes.len() && (bytes[cursor] == b':' || bytes[cursor] == b'=') {
                    cursor += 1;
                    while cursor < bytes.len() && (bytes[cursor] == b' ' || bytes[cursor] == b'\t')
                    {
                        cursor += 1;
                    }
                    let val_start = cursor;
                    if val_start < bytes.len()
                        && (bytes[val_start] == b'"' || bytes[val_start] == b'\'')
                    {
                        let quote = bytes[val_start];
                        let mut scan = val_start + 1;
                        let mut escaped = false;
                        let mut close_pos = None;
                        while scan < bytes.len() {
                            let b = bytes[scan];
                            if b == b'\r' || b == b'\n' {
                                break;
                            }
                            if escaped {
                                escaped = false;
                                scan += 1;
                                continue;
                            }
                            if b == b'\\' {
                                escaped = true;
                                scan += 1;
                                continue;
                            }
                            if b == quote {
                                close_pos = Some(scan);
                                break;
                            }
                            scan += 1;
                        }
                        if let Some(end_q) = close_pos {
                            let inner = &text[val_start + 1..end_q];
                            if !inner.is_empty() && !inner.starts_with("[REDACTED") {
                                out.push_str(&text[i..=val_start]);
                                out.push_str("[REDACTED]");
                                out.push(quote as char);
                                i = end_q + 1;
                                continue;
                            }
                        } else {
                            // Unterminated quote (log cut at its size cap or a crash mid-write): mask up to line end.
                            let inner = &text[val_start + 1..scan];
                            if !inner.is_empty() && !inner.starts_with("[REDACTED") {
                                out.push_str(&text[i..=val_start]);
                                out.push_str("[REDACTED]");
                                i = scan;
                                continue;
                            }
                        }
                    } else if val_start < bytes.len() {
                        let mut val_end = text.len();
                        for (offset, ch) in text[val_start..].char_indices() {
                            if ch.is_whitespace()
                                || matches!(
                                    ch,
                                    '&' | ',' | ';' | '"' | '\'' | ')' | ']' | '}' | '<' | '>'
                                )
                            {
                                val_end = val_start + offset;
                                break;
                            }
                        }
                        let val = &text[val_start..val_end];
                        if !val.is_empty() && !val.starts_with("[REDACTED") {
                            if key.eq_ignore_ascii_case("authorization")
                                && val_end < bytes.len()
                                && (bytes[val_end] == b' ' || bytes[val_end] == b'\t')
                            {
                                let mut cred_start = val_end;
                                while cred_start < bytes.len()
                                    && (bytes[cred_start] == b' ' || bytes[cred_start] == b'\t')
                                {
                                    cred_start += 1;
                                }
                                let mut cred_end = text.len();
                                for (offset, ch) in text[cred_start..].char_indices() {
                                    if ch.is_whitespace()
                                        || matches!(
                                            ch,
                                            '&' | ','
                                                | ';'
                                                | '"'
                                                | '\''
                                                | ')'
                                                | ']'
                                                | '}'
                                                | '<'
                                                | '>'
                                        )
                                    {
                                        cred_end = cred_start + offset;
                                        break;
                                    }
                                }
                                let cred = &text[cred_start..cred_end];
                                if !cred.is_empty() {
                                    if cred.starts_with("[REDACTED") {
                                        out.push_str(&text[i..cred_end]);
                                        i = cred_end;
                                        continue;
                                    }
                                    out.push_str(&text[i..val_start]);
                                    out.push_str("[REDACTED]");
                                    i = cred_end;
                                    continue;
                                }
                            }
                            out.push_str(&text[i..val_start]);
                            out.push_str("[REDACTED]");
                            i = val_end;
                            continue;
                        }
                    }
                }
            }
        }

        let ch = text[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

fn redact_sensitive_with_env_paths(
    text: &str,
    extra_secrets: &[&str],
    env_paths: &[(&str, &str)],
) -> String {
    let mut out = text.to_string();
    for secret in extra_secrets {
        if !secret.is_empty() {
            out = out.replace(secret, "[REDACTED_TOKEN]");
        }
    }
    let mut normalized_envs: Vec<(String, &str)> = env_paths
        .iter()
        .filter_map(|&(raw, placeholder)| {
            let trimmed = raw.trim().trim_end_matches(|c| c == '\\' || c == '/');
            if trimmed.len() >= 3 && trimmed != "/" {
                Some((trimmed.to_string(), placeholder))
            } else {
                None
            }
        })
        .collect();
    // Replace longer specific roots (e.g. %LOCALAPPDATA%/%APPDATA%) before parent home roots.
    normalized_envs.sort_by(|a, b| b.0.len().cmp(&a.0.len()));

    for (trimmed, placeholder) in normalized_envs {
        let forward = trimmed.replace('\\', "/");
        let backslash = trimmed.replace('/', "\\");
        let doubled = backslash.replace('\\', "\\\\");
        let mut seen: Vec<String> = Vec::with_capacity(4);
        for variant in [doubled, trimmed, backslash, forward] {
            if !seen.iter().any(|existing| existing == &variant) {
                out = replace_ascii_case_insensitive(&out, &variant, placeholder);
                seen.push(variant);
            }
        }
    }
    let out = redact_home_paths(&out);
    let out = redact_bearer_and_userinfo(&out);
    redact_prefixed_keys_and_pairs(&out)
}

#[cfg(test)]
fn redact_sensitive_with_homes(
    text: &str,
    extra_secrets: &[&str],
    userprofile: Option<&str>,
    home: Option<&str>,
) -> String {
    let mut env_paths: Vec<(&str, &str)> = Vec::new();
    if let Some(val) = userprofile {
        env_paths.push((val, "%USERPROFILE%"));
    }
    if let Some(val) = home {
        env_paths.push((val, "<HOME>"));
    }
    redact_sensitive_with_env_paths(text, extra_secrets, &env_paths)
}

pub(crate) fn redact_sensitive(text: &str, extra_secrets: &[&str]) -> String {
    let env_values: Vec<(Option<String>, &str)> = [
        ("LOCALAPPDATA", "%LOCALAPPDATA%"),
        ("APPDATA", "%APPDATA%"),
        ("USERPROFILE", "%USERPROFILE%"),
        ("HOME", "<HOME>"),
    ]
    .into_iter()
    .map(|(name, placeholder)| {
        (
            std::env::var_os(name).map(|v| v.to_string_lossy().into_owned()),
            placeholder,
        )
    })
    .collect();
    let env_refs: Vec<(&str, &str)> = env_values
        .iter()
        .filter_map(|(val, placeholder)| val.as_deref().map(|s| (s, *placeholder)))
        .collect();
    redact_sensitive_with_env_paths(text, extra_secrets, &env_refs)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redact_sensitive_scrubs_home_directories_and_preserves_http_urls() {
        let input = concat!(
            "profile=C:\\Users\\Jane Doe\\AppData\\Local\\Amadeus\n",
            "case=c:\\users\\jane doe\\Desktop\n",
            "json=\"C:\\\\Users\\\\Jane Doe\\\\data\"\n",
            "fwd=C:/Users/Jane Doe/cache\n",
            "other_win=D:\\Users\\张三\\Documents\\file.txt\n",
            "posix=/home/alice/.config/amadeus and /Users/bob/Library/Logs\n",
            "mac=\"/Users/bob/Desktop\"\n",
            "safe_url=https://example.com/home/docs\n",
        );
        let redacted = redact_sensitive_with_homes(
            input,
            &[],
            Some(r"C:\Users\Jane Doe"),
            Some("/home/alice"),
        );
        assert!(!redacted.contains("Jane Doe"));
        assert!(!redacted.contains("jane doe"));
        assert!(!redacted.contains("张三"));
        assert!(!redacted.contains("/home/alice"));
        assert!(!redacted.contains("/Users/bob"));
        assert!(redacted.contains("%USERPROFILE%"));
        assert!(redacted.contains("<HOME>"));
        assert!(redacted.contains("D:\\Users\\<USER>\\Documents\\file.txt"));
        assert!(redacted.contains("/Users/<USER>/Library/Logs"));
        assert!(redacted.contains("https://example.com/home/docs"));
    }

    #[test]
    fn redact_sensitive_scrubs_tokens_keys_headers_and_preserves_safe_identifiers() {
        let hex_token = "a1b2c3d4e5f60718293a4b5c6d7e8f90112233445566778899aabbccddeeff00";
        let input = format!(
            concat!(
                "local={local}\n",
                "auth=Authorization: Bearer jwt-secret-12345\n",
                "json_auth=\"Authorization\": \"Bearer jwt-json-67890\"\n",
                "basic=Authorization: Basic dXNlcjpwYXNz\n",
                "hdr=x-amadeus-token: amadeus-hdr-secret\n",
                "hdr2=x-goog-api-key: goog-hdr-secret\nx-api-key: anthropic-hdr-secret\n",
                "q=https://user:s3cr3t@proxy.local:8080/v1?token=querytok123&key=rawquerykey999&ok=1\n",
                "kv=api_key=super-secret password=\"pass word!\"\n",
                "keys=sk-proj1234567890 AIzaSyDummyKey1234567890 AQ.Ab8RN6abcdef1234567890_x. AQ.Ab8RN6.dotted123456 ghp_1234567890ab gho_1234567890ab ghu_1234567890ab github_pat_1234567890ab\n",
                "providers=4f8a9c12e3b4567890abcdef12345678.AbCdEf0123456789 tp-mimo0123456789abcdef bce-v3/ALTAK-0123456789ab/a1b2c3d4e5f60718293a4b5c6d7e8f90 ms-12345678-90ab-cdef-1234-567890abcdef xai-grok0123456789ab gsk_0123456789abcdefABCDEF tgp_v1_0123456789abcdefABCDEF fw_0123456789abcdefABCDEF csk-0123456789abcdefABCDEF nvapi-0123456789abcdefABCDEF pplx-0123456789abcdefABCDEF hf_0123456789abcdefABCDEF vck_0123456789abcdefABCDEF tvly-dev-0123456789ab fc-0123456789abcdef eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzNDUifQ.c2lnbmF0dXJlMTIzNDU2Nzg\n",
                "hex={hex_token}\n",
                "safe=disk-1234567890 token_count=42 max_tokens=512 AQ.short tp-link ms-windows-store fooAQ.Ab8RN6abcdef1234567890\n",
            ),
            local = "live-local-token-xyz",
            hex_token = hex_token,
        );
        let redacted = redact_sensitive_with_homes(&input, &["live-local-token-xyz"], None, None);
        for forbidden in [
            "live-local-token-xyz",
            "jwt-secret-12345",
            "jwt-json-67890",
            "dXNlcjpwYXNz",
            "amadeus-hdr-secret",
            "goog-hdr-secret",
            "anthropic-hdr-secret",
            "user:s3cr3t",
            "querytok123",
            "rawquerykey999",
            "super-secret",
            "pass word!",
            "sk-proj1234567890",
            "AIzaSyDummyKey1234567890",
            "AQ.Ab8RN6abcdef1234567890_x",
            "AQ.Ab8RN6.dotted123456",
            "ghp_1234567890ab",
            "gho_1234567890ab",
            "ghu_1234567890ab",
            "github_pat_1234567890ab",
            "4f8a9c12e3b4567890abcdef12345678.AbCdEf0123456789",
            "tp-mimo0123456789abcdef",
            "bce-v3/ALTAK-0123456789ab/a1b2c3d4e5f60718293a4b5c6d7e8f90",
            "ms-12345678-90ab-cdef-1234-567890abcdef",
            "xai-grok0123456789ab",
            "gsk_0123456789abcdefABCDEF",
            "tgp_v1_0123456789abcdefABCDEF",
            "fw_0123456789abcdefABCDEF",
            "csk-0123456789abcdefABCDEF",
            "nvapi-0123456789abcdefABCDEF",
            "pplx-0123456789abcdefABCDEF",
            "hf_0123456789abcdefABCDEF",
            "vck_0123456789abcdefABCDEF",
            "tvly-dev-0123456789ab",
            "fc-0123456789abcdef",
            "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzNDUifQ.c2lnbmF0dXJlMTIzNDU2Nzg",
            hex_token,
        ] {
            assert!(
                !redacted.contains(forbidden),
                "leaked secret {forbidden:?} in {redacted}"
            );
        }
        assert!(redacted.contains("[REDACTED_KEY]."));
        assert!(redacted.contains("&key=[REDACTED]&ok=1"));
        assert!(redacted.contains("disk-1234567890"));
        assert!(redacted.contains("token_count=42 max_tokens=512 AQ.short tp-link ms-windows-store fooAQ.Ab8RN6abcdef1234567890"));
        assert!(redacted.contains("ok=1"));
    }

    #[test]
    fn redact_sensitive_handles_redirected_env_dirs_and_cross_platform_slashes() {
        let input = concat!(
            "local=D:\\Profiles\\Alice\\AppData\\Local\\Amadeus\\logs\\app.log\n",
            "local_fwd=D:/Profiles/Alice/AppData/Local/Amadeus/logs\n",
            "local_json=\"D:\\\\Profiles\\\\Alice\\\\AppData\\\\Local\\\\Amadeus\"\n",
            "roaming=E:\\CustomRoaming\\Alice\\cfg\n",
            "home_dir=D:\\Profiles\\Alice\\Desktop\n",
            "posix_custom=/mnt/custom-home/bob/data\n",
            "posix_escaped=/mnt/custom-home/bob\n",
        );
        let envs = [
            ("D:\\Profiles\\Alice\\AppData\\Local", "%LOCALAPPDATA%"),
            ("E:\\CustomRoaming\\Alice", "%APPDATA%"),
            ("D:\\Profiles\\Alice", "%USERPROFILE%"),
            ("/mnt/custom-home/bob", "<HOME>"),
        ];
        let redacted = redact_sensitive_with_env_paths(input, &[], &envs);
        assert!(!redacted.contains("Alice"));
        assert!(!redacted.contains("bob"));
        assert!(redacted.contains("%LOCALAPPDATA%\\Amadeus\\logs\\app.log"));
        assert!(redacted.contains("%LOCALAPPDATA%/Amadeus/logs"));
        assert!(redacted.contains("%LOCALAPPDATA%\\\\Amadeus"));
        assert!(redacted.contains("%APPDATA%\\cfg"));
        assert!(redacted.contains("%USERPROFILE%\\Desktop"));
        assert!(redacted.contains("<HOME>/data"));
    }

    #[test]
    fn redact_masks_unterminated_quoted_values_before_newline_and_at_eof() {
        assert_eq!(
            redact_prefixed_keys_and_pairs("api_key=\"unclosedSecret123\nnext=ok"),
            "api_key=\"[REDACTED]\nnext=ok"
        );
        assert_eq!(
            redact_prefixed_keys_and_pairs("{\"token\": \"crlfSecret456\r\nnext=ok"),
            "{\"token\": \"[REDACTED]\r\nnext=ok"
        );
        assert_eq!(
            redact_prefixed_keys_and_pairs("{\"token\": \"eofSecret789"),
            "{\"token\": \"[REDACTED]"
        );
        assert_eq!(
            redact_prefixed_keys_and_pairs("password='trailSecret\\"),
            "password='[REDACTED]"
        );
        assert_eq!(
            redact_prefixed_keys_and_pairs("api_key=\"esc\\\"aped\\秘密"),
            "api_key=\"[REDACTED]"
        );
        assert_eq!(
            redact_prefixed_keys_and_pairs("api_key=\"\nok"),
            "api_key=\"\nok"
        );
        assert_eq!(
            redact_prefixed_keys_and_pairs("token=\"[REDACTED]"),
            "token=\"[REDACTED]"
        );

        let redacted = redact_sensitive_with_homes(
            "ok line\n\"access_token\": \"halfWrittenSecretAbc\\",
            &[],
            None,
            None,
        );
        assert!(
            !redacted.contains("halfWritten"),
            "leaked fragment in {redacted}"
        );
        assert!(
            redacted.ends_with("[REDACTED]"),
            "residue after mask in {redacted}"
        );
    }
}
