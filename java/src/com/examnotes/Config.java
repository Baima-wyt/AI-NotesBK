package com.examnotes;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;

/** 读取项目根目录的 config.json（同样被 Python 端使用）。 */
public final class Config {
    private final Map<String, Object> data;

    @SuppressWarnings("unchecked")
    public Config(String path) throws IOException {
        String txt = Files.readString(Path.of(path));
        this.data = (Map<String, Object>) Json.parse(txt);
    }

    public String get(String key) {
        Object v = data.get(key);
        return v == null ? null : v.toString();
    }
}
