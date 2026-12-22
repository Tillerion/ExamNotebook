package dev.examnotebook.web;

import org.junit.Test;
import static org.junit.Assert.*;
import java.util.Base64;
import java.nio.charset.StandardCharsets;

public class ExportFileTest {
    private static final String BASE = "https://computer.test";
    private static final String MD = "text/markdown";

    @Test public void savesExactBytesOnlyAfterCompletion() {
        check(BASE + "/paper", "paper.pdf", "application/pdf", "%PDF-1.7\n%%EOF".getBytes());
        check("blob:" + BASE + "/id", "笔记.md", MD, "# 标题\n内容".getBytes(StandardCharsets.UTF_8));
        check("data:image/svg+xml", "图.svg", "image/svg+xml", "<svg></svg>".getBytes());
        check("data:image/png", "图.png", "image/png", new byte[]{-119,80,78,71,13,10,26,10});
    }

    private void check(String source, String name, String type, byte[] bytes) {
        ExportFile file = new ExportFile(BASE, source, name, type, bytes.length);
        assertFalse(file.valid());
        file.append(Base64.getEncoder().encodeToString(bytes));
        assertTrue(file.valid());
        assertArrayEquals(bytes, file.bytes);
        assertThrows(IllegalArgumentException.class, () -> file.append("QQ=="));
    }

    @Test public void rejectsUnsupportedSourcesTypesPathsSizesAndContent() {
        for (String bad : new String[]{"file:///path", "data:text/html", "blob:null/id", BASE + ".evil/",
                BASE + "@evil/", "blob:" + BASE + ".evil/id", "content://docs/abc"})
            assertThrows(bad, IllegalArgumentException.class, () -> new ExportFile(BASE, bad, "note.md", MD, 1));
        for (String name : new String[]{"../a.md", "..\\a.md", "bad\u202emd.md", ".md", "x.pdf", "x.exe", "x.md\n"})
            assertThrows(name, IllegalArgumentException.class, () -> new ExportFile(BASE, BASE, name, MD, 1));
        for (int n : new int[]{0, -1, ExportFile.LIMIT + 1})
            assertThrows(IllegalArgumentException.class, () -> new ExportFile(BASE, BASE, "a.md", MD, n));
        ExportFile forged = new ExportFile(BASE, BASE, "x.pdf", "application/pdf", 1);
        forged.append("QQ==");
        assertFalse(forged.valid());
    }
}
