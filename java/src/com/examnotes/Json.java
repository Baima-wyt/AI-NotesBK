package com.examnotes;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 极简 JSON 解析器，仅覆盖本方案所需子集：
 * 对象 {}、数组 []、字符串、数字、true/false/null。
 * 足以解析视觉模型返回的结构化结果，避免引入第三方依赖。
 */
public final class Json {
    private final String s;
    private int i;

    private Json(String s) { this.s = s; this.i = 0; }

    /** 解析失败时抛出，携带出错位置的原始文本片段，便于排查模型输出。 */
    public static final class JsonException extends RuntimeException {
        private static final long serialVersionUID = 1L;

        public JsonException(String msg) { super(msg); }
    }

    public static Object parse(String text) {
        if (text == null) throw new JsonException("JSON 输入为 null");
        return new Json(text).parseValue();
    }

    /**
     * 从模型输出中解析顶层 JSON 对象。
     * 视觉模型常把 JSON 包在 ```json 代码围栏里，或前后附带说明文字，
     * 因此这里先截取第一个完整的 {...} 片段再解析，避免整体解析失败。
     */
    public static Map<String, Object> parseObject(String text) {
        String body = extractObject(text);
        Object v = parse(body);
        if (!(v instanceof Map)) throw new JsonException("顶层不是 JSON 对象: " + preview(body));
        @SuppressWarnings("unchecked")
        Map<String, Object> m = (Map<String, Object>) v;
        return m;
    }

    /** 截取 text 中第一个括号配对完整的 {...} 片段（跳过字符串内的花括号）。 */
    private static String extractObject(String text) {
        if (text == null) throw new JsonException("JSON 输入为 null");
        int start = text.indexOf('{');
        if (start < 0) throw new JsonException("未找到 JSON 对象，模型输出不是 JSON: " + preview(text));

        int depth = 0;
        boolean inStr = false;
        boolean escaped = false;
        for (int k = start; k < text.length(); k++) {
            char c = text.charAt(k);
            if (inStr) {
                if (escaped) escaped = false;
                else if (c == '\\') escaped = true;
                else if (c == '"') inStr = false;
                continue;
            }
            if (c == '"') inStr = true;
            else if (c == '{') depth++;
            else if (c == '}') {
                depth--;
                if (depth == 0) return text.substring(start, k + 1);
            }
        }
        throw new JsonException("JSON 对象未正确闭合: " + preview(text));
    }

    private static String preview(String text) {
        String t = text.replace("\n", "\\n").replace("\r", "");
        return t.length() > 200 ? t.substring(0, 200) + "..." : t;
    }

    private void skipWs() {
        while (i < s.length() && Character.isWhitespace(s.charAt(i))) i++;
    }

    /** 返回当前非空白字符；已到末尾则报错，避免 StringIndexOutOfBounds。 */
    private char peek() {
        skipWs();
        if (i >= s.length()) throw new JsonException("JSON 在偏移 " + i + " 处意外结束");
        return s.charAt(i);
    }

    private Object parseValue() {
        char c = peek();
        if (c == '{') return parseObject();
        if (c == '[') return parseArray();
        if (c == '"') return parseString();
        if (c == 't' || c == 'f') return parseBool();
        if (c == 'n') {
            if (s.startsWith("null", i)) { i += 4; return null; }
            throw new JsonException("无法解析的字面量: " + preview(s.substring(i)));
        }
        return parseNumber();
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> parseObject() {
        Map<String, Object> m = new LinkedHashMap<>();
        i++;
        if (peek() == '}') { i++; return m; }
        while (true) {
            skipWs();
            String key = parseString();
            skipWs();
            if (peek() != ':') throw new JsonException("缺少 ':' : " + preview(s.substring(i)));
            i++; // ':'
            Object val = parseValue();
            m.put(key, val);
            char c = peek();
            if (c == ',') { i++; continue; }
            if (c == '}') { i++; break; }
            throw new JsonException("对象语法错误，期望 ',' 或 '}': " + preview(s.substring(i)));
        }
        return m;
    }

    @SuppressWarnings("unchecked")
    private List<Object> parseArray() {
        List<Object> l = new ArrayList<>();
        i++;
        if (peek() == ']') { i++; return l; }
        while (true) {
            l.add(parseValue());
            char c = peek();
            if (c == ',') { i++; continue; }
            if (c == ']') { i++; break; }
            throw new JsonException("数组语法错误，期望 ',' 或 ']': " + preview(s.substring(i)));
        }
        return l;
    }

    private String parseString() {
        i++; // opening quote
        StringBuilder sb = new StringBuilder();
        while (i < s.length()) {
            char c = s.charAt(i++);
            if (c == '"') break;
            if (c == '\\') {
                if (i >= s.length()) throw new JsonException("字符串转义在末尾截断");
                char e = s.charAt(i++);
                switch (e) {
                    case '"': sb.append('"'); break;
                    case '\\': sb.append('\\'); break;
                    case '/': sb.append('/'); break;
                    case 'b': sb.append('\b'); break;
                    case 'f': sb.append('\f'); break;
                    case 'n': sb.append('\n'); break;
                    case 'r': sb.append('\r'); break;
                    case 't': sb.append('\t'); break;
                    case 'u':
                        if (i + 4 > s.length()) throw new JsonException("\\u 转义不完整");
                        sb.append((char) Integer.parseInt(s.substring(i, i + 4), 16));
                        i += 4;
                        break;
                    default: sb.append(e);
                }
            } else {
                sb.append(c);
            }
        }
        return sb.toString();
    }

    private Object parseNumber() {
        int start = i;
        while (i < s.length() && "0123456789+-.eE".indexOf(s.charAt(i)) >= 0) i++;
        String n = s.substring(start, i);
        if (n.isEmpty()) throw new JsonException("无法解析的值: " + preview(s.substring(start)));
        try {
            if (n.contains(".") || n.contains("e") || n.contains("E")) return Double.parseDouble(n);
            return Long.parseLong(n);
        } catch (NumberFormatException ex) {
            throw new JsonException("非法数字: " + n);
        }
    }

    private boolean parseBool() {
        if (s.startsWith("true", i)) { i += 4; return true; }
        if (s.startsWith("false", i)) { i += 5; return false; }
        throw new JsonException("非法布尔字面量: " + preview(s.substring(i)));
    }
}
