/**
 * Redacts user profile paths, URL credentials/keys, Bearer tokens, recognized API keys
 * across all providers AMADEUS supports, local hex tokens, and sensitive headers/KV pairs.
 */
export function sanitizeDiagnosticsText(input: string): string {
  if (!input) {
    return '';
  }
  let out = input;
  // Windows user profile segments (preserve drive/prefix for path debugging, strip username).
  out = out.replace(
    /([A-Za-z]:(?:\\\\|\\|\/)Users(?:\\\\|\\|\/))([^\\/\r\n"'`<>|;,]+)/gi,
    (_m, prefix: string, user: string) => (user === '<USER>' ? _m : `${prefix}<USER>`),
  );
  // POSIX / macOS home directories without altering HTTP URLs like https://example.com/home/docs.
  out = out.replace(
    /(^|[^A-Za-z0-9_-])(\/(?:home|Users)\/)([^\\/\s"'`<>|:;,)[\]{}?#]+)/g,
    (m, lead: string, root: string, user: string) =>
      user === '<USER>' ? m : `${lead}${root}<USER>`,
  );
  // URL userinfo credentials.
  out = out.replace(/(:\/\/)([^\s/@"'?#]+:[^\s/@"'?#]+)@/g, '$1[REDACTED]@');
  // Query-string API key parameter (e.g. Gemini ?key=... or &key=...).
  out = out.replace(
    /([?&]key=)([^\s"'`<>&#)\]}]+)/gi,
    (full, prefix: string, val: string) =>
      !val || val.startsWith('[REDACTED') ? full : `${prefix}[REDACTED]`,
  );
  // Bearer credentials.
  out = out.replace(/\bBearer[ \t]+([^\s"',;)\]}<>]+)/gi, (full, tok: string) =>
    tok.startsWith('[REDACTED') ? full : 'Bearer [REDACTED]',
  );
  // Recognizable API keys (all supported LLM/search providers) and GitHub tokens.
  out = out.replace(
    /(^|[^A-Za-z0-9_-])((?:sk-|tvly-|fc-|xai-)[A-Za-z0-9_-]{8,}|tp-[A-Za-z0-9_-]{12,}|ms-[0-9a-fA-F-]{16,}|(?:gsk_|tgp_v1_|fw_|csk-|nvapi-|pplx-|vck_)[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{16,}|AIza[A-Za-z0-9_-]{10,}|AQ\.[A-Za-z0-9._-]{9,}[A-Za-z0-9_-]|bce-v3\/[A-Za-z0-9_-]{10,}\/[0-9a-fA-F]{32,}|[0-9a-fA-F]{32}\.[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|(?:gh[pousr]|github_pat)_[A-Za-z0-9_]{8,})/g,
    '$1[REDACTED_KEY]',
  );
  // Standalone 64-char hex local tokens.
  out = out.replace(
    /(^|[^A-Za-z0-9_])([0-9a-fA-F]{64})(?![A-Za-z0-9_])/g,
    '$1[REDACTED_TOKEN]',
  );
  // Sensitive headers, env vars, JSON keys, and query parameters (quoted values).
  out = out.replace(
    /(^|[^A-Za-z0-9_])((?:amadeus_local_api_token|x-amadeus-token|x-goog-api-key|x-api-key|authorization|client_secret|refresh_token|access_token|secret_key|id_token|password|api_key|api-key|apikey|passwd|token|pwd)["']?[ \t]*[:=][ \t]*)(["'])([^"'\r\n]*)\3/gi,
    (full, lead: string, prefix: string, quote: string, val: string) =>
      !val || val.startsWith('[REDACTED')
        ? full
        : `${lead}${prefix}${quote}[REDACTED]${quote}`,
  );
  // Authorization header with scheme + unquoted credential (e.g. Basic <b64>).
  out = out.replace(
    /(^|[^A-Za-z0-9_])(authorization[ \t]*:[ \t]*)(?!Bearer[ \t]+\[REDACTED)([A-Za-z]+[ \t]+)?([^\s"',;)\]}<>]+)/gi,
    (full, lead: string, prefix: string, _scheme: string | undefined, val: string) =>
      val.startsWith('[REDACTED') ? full : `${lead}${prefix}[REDACTED]`,
  );
  // Unquoted sensitive key=value / header: value pairs.
  out = out.replace(
    /(^|[^A-Za-z0-9_])((?:amadeus_local_api_token|x-amadeus-token|x-goog-api-key|x-api-key|authorization|client_secret|refresh_token|access_token|secret_key|id_token|password|api_key|api-key|apikey|passwd|token|pwd)[ \t]*[:=][ \t]*)([^\s"',;)\]}<>&]+)/gi,
    (full, lead: string, prefix: string, val: string) => {
      if (!val || val.startsWith('[REDACTED')) {
        return full;
      }
      if (/^authorization[ \t]*:/i.test(prefix) && /^bearer$/i.test(val)) {
        return full;
      }
      return `${lead}${prefix}[REDACTED]`;
    },
  );
  return out;
}
