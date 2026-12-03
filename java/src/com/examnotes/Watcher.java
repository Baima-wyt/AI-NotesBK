package com.examnotes;

import java.io.BufferedReader;
import java.io.File;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardWatchEventKinds;
import java.nio.file.WatchEvent;
import java.nio.file.WatchKey;
import java.nio.file.WatchService;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Java 监视/编排服务（方案中的 Java 部分）
 * 职责：
 *   1. 监视 Obsidian 仓库的 attachments/ 目录；
 *   2. 新截图出现时，调用 Python 视觉识别微服务（ocr_client.py）；
 *   3. 解析 Python 返回的 JSON，构建带 LaTeX 的 Markdown 草稿 + 知识点链接 + 复习闪卡；
 *   4. 写入 00-Inbox/（半自动确认区，绝不自动归档）。
 */
public final class Watcher {
    private static Config cfg;
    private static Path vault, inbox, attach;
    private static String pythonExe, ocrScript;
    private static final Set<String> EXT = new HashSet<>(Set.of(
            ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"));

    public static void main(String[] args) throws Exception {
        String cfgPath = args.length > 0 ? args[0] : "config.json";
        cfg = new Config(cfgPath);
        vault = Path.of(require("vault_path"));
        inbox = vault.resolve(require("inbox_dir"));
        attach = vault.resolve(require("attachments_dir"));
        // 默认解释器名跨平台：Windows 是 python，Linux/macOS 通常只有 python3
        String defaultPython = System.getProperty("os.name", "").toLowerCase().contains("win")
                ? "python" : "python3";
        pythonExe = cfg.get("python_exe") == null ? defaultPython : cfg.get("python_exe");

        // ocr_script 允许相对路径：相对 config.json 所在目录（即项目根）解析，
        // 这样无论从哪个工作目录启动 Java 服务都能找到脚本。
        String scriptRaw = cfg.get("ocr_script") == null ? "python/ocr_client.py" : cfg.get("ocr_script");
        Path script = Path.of(scriptRaw);
        if (!script.isAbsolute()) {
            Path cfgDir = Path.of(cfgPath).toAbsolutePath().getParent();
            script = (cfgDir == null ? Path.of("").toAbsolutePath() : cfgDir).resolve(script).normalize();
        }
        ocrScript = script.toString();

        inbox.toFile().mkdirs();
        attach.toFile().mkdirs();

        // 启动时先处理已存在的图片
        try (DirectoryStream<Path> ds = Files.newDirectoryStream(attach)) {
            for (Path p : ds) if (!p.toFile().isDirectory()) process(p);
        }

        System.out.println("监视目录: " + attach + "  (Ctrl+C 退出)");
        try (WatchService ws = java.nio.file.FileSystems.getDefault().newWatchService()) {
            attach.register(ws, StandardWatchEventKinds.ENTRY_CREATE);
            while (true) {
                WatchKey key = ws.take();
                for (WatchEvent<?> ev : key.pollEvents()) {
                    if (ev.kind() == StandardWatchEventKinds.OVERFLOW) continue;
                    Path name = (Path) ev.context();
                    process(attach.resolve(name));
                }
                if (!key.reset()) break;
            }
        }
    }

    private static void process(Path img) {
        String lower = img.getFileName().toString().toLowerCase();
        boolean supported = false;
        for (String e : EXT) if (lower.endsWith(e)) supported = true;
        if (!supported) return;

        Path done = img.resolveSibling(img.getFileName().toString() + ".done");
        if (Files.exists(done)) return;

        try {
            ProcessBuilder pb = new ProcessBuilder(pythonExe, ocrScript, img.toAbsolutePath().toString());
            pb.redirectErrorStream(false);
            Process p = pb.start();

            // stderr 必须并发读取：若先读完 stdout 再读 stderr，
            // 子进程可能因 stderr 管道写满而阻塞，造成死锁。
            StringBuilder err = new StringBuilder();
            Thread errPump = new Thread(() -> {
                try (BufferedReader br = new BufferedReader(
                        new InputStreamReader(p.getErrorStream(), StandardCharsets.UTF_8))) {
                    String line;
                    while ((line = br.readLine()) != null) err.append(line).append('\n');
                } catch (IOException ignored) {
                    // 子进程退出时流被关闭，忽略即可
                }
            }, "stderr-pump");
            errPump.setDaemon(true);
            errPump.start();

            StringBuilder out = new StringBuilder();
            try (BufferedReader br = new BufferedReader(
                    new InputStreamReader(p.getInputStream(), StandardCharsets.UTF_8))) {
                String line;
                while ((line = br.readLine()) != null) out.append(line).append('\n');
            }
            int code = p.waitFor();
            errPump.join(5000);
            if (code != 0) {
                System.err.println("[ERR] python 退出码 " + code + ":\n" + err);
                return;
            }

            String raw = out.toString().trim();
            if (raw.isEmpty()) {
                System.err.println("[ERR] python 未返回任何内容，stderr:\n" + err);
                return;
            }
            Map<String, Object> data = Json.parseObject(raw);
            String draft = buildDraft(data, img);
            String stamp = LocalDate.now().toString();
            String base = img.getFileName().toString();
            base = base.substring(0, base.lastIndexOf('.'));
            Path outFile = inbox.resolve(stamp + "-" + base + ".md");
            Files.writeString(outFile, draft, StandardCharsets.UTF_8);
            Files.writeString(done, "processed", StandardCharsets.UTF_8);
            System.out.println("[OK] 草稿已写入: " + outFile);
        } catch (Exception e) {
            System.err.println("[ERR] 处理 " + img.getFileName() + " 失败: " + e);
        }
    }

    @SuppressWarnings("unchecked")
    private static String buildDraft(Map<String, Object> data, Path img) {
        List<Object> kps = asList(data.get("knowledge_points"));
        List<Object> tags = asList(data.get("tags"));
        String md = str(data.get("markdown"));
        List<Object> sr = asList(data.get("sr_cards"));

        StringBuilder sb = new StringBuilder();
        Object subjObj = data.get("subject");
        String subject = str(subjObj);
        if (subject.isEmpty() && !tags.isEmpty()) subject = str(tags.get(0));

        sb.append("---\n");
        sb.append("tags: [").append(join(tags)).append("]\n");
        sb.append("subject: ").append(subject).append("\n");
        sb.append("knowledge_points: [").append(join(kps)).append("]\n");
        sb.append("status: draft\n---\n\n");
        sb.append("# 草稿（待确认）\n\n");
        sb.append("![[").append(img.getFileName().toString()).append("]]\n\n");
        sb.append(md).append("\n\n");
        sb.append("## 建议知识点链接\n");
        for (Object k : kps) sb.append("- [[").append(k).append("]]\n");
        // 复习闪卡：使用 Obsidian Spaced Repetition 插件认可的语法
        // （#flashcards 标签 + "Q::\nA" 块语法），否则复习功能不生效。
        sb.append("\n## 复习闪卡（Spaced Repetition）\n#flashcards\n\n");
        for (Object c : sr) {
            if (c instanceof Map) {
                Map<?, ?> m = (Map<?, ?>) c;
                String q = str(m.get("q")).replace("\n", " ").trim();
                String a = str(m.get("a")).strip();
                sb.append(q).append("::\n").append(a).append("\n\n");
            }
        }
        return sb.toString();
    }

    @SuppressWarnings("unchecked")
    private static List<Object> asList(Object o) {
        if (o instanceof List) return (List<Object>) o;
        return new ArrayList<>();
    }

    private static String str(Object o) {
        return o == null ? "" : o.toString();
    }

    private static String join(List<Object> list) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < list.size(); i++) {
            if (i > 0) sb.append(", ");
            sb.append(list.get(i));
        }
        return sb.toString();
    }

    private static String require(String key) {
        String v = cfg.get(key);
        if (v == null) throw new IllegalStateException("config.json 缺少字段: " + key);
        return v;
    }
}
