package dev.examnotebook.web;

import java.nio.ByteBuffer;
import java.nio.charset.*;
import java.util.Base64;
import java.util.Locale;

/** The only allowed write payloads. No URI, path or credentials ever go to a downloader. */
final class ExportFile {
    static final int LIMIT = 16 * 1024 * 1024;
    final String name, mime;
    final byte[] bytes;
    private int position;

    ExportFile(String origin, String source, String name, String mime, int size) {
        if (size < 1 || size > LIMIT || name == null || name.startsWith(".") ||
                name.length() > 128 || name.getBytes(StandardCharsets.UTF_8).length > 220 ||
                !name.equals(name.trim()) || name.matches("(?s).*[\\\\/:*?\"<>|\\p{Cc}\\p{Cf}].*"))
            throw new IllegalArgumentException();
        if (!(source.equals("data:" + mime) ||
                source.startsWith("blob:" + origin + "/") && Gateway.allows(origin, source.substring(5)) ||
                Gateway.allows(origin, source))) throw new IllegalArgumentException();
        String lower = name.toLowerCase(Locale.ROOT);
        if (!(lower.endsWith(".png") && mime.equals("image/png") ||
                lower.endsWith(".svg") && mime.equals("image/svg+xml") ||
                lower.endsWith(".pdf") && mime.equals("application/pdf") ||
                lower.endsWith(".md") && mime.equals("text/markdown"))) throw new IllegalArgumentException();
        this.name = name;
        this.mime = mime;
        bytes = new byte[size];
    }

    void append(String encoded) {
        if (encoded.length() > 32768) throw new IllegalArgumentException();
        byte[] chunk = Base64.getDecoder().decode(encoded);
        if (chunk.length == 0 || position + chunk.length > bytes.length) throw new IllegalArgumentException();
        System.arraycopy(chunk, 0, bytes, position, chunk.length);
        position += chunk.length;
    }

    boolean valid() {
        if (position != bytes.length) return false;
        if (mime.equals("image/png") || mime.equals("application/pdf")) {
            String prefix = new String(bytes, 0, Math.min(8, position), StandardCharsets.ISO_8859_1);
            return mime.equals("image/png") ? prefix.equals("\u0089PNG\r\n\u001a\n") : prefix.startsWith("%PDF-");
        }
        try {
            StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes));
        } catch (CharacterCodingException invalid) { return false; }
        for (byte b : bytes) if (b == 0) return false;
        if (mime.equals("text/markdown")) return true;
        String head = new String(bytes, 0, Math.min(1024, position), StandardCharsets.UTF_8);
        return head.matches("(?s)^\ufeff?\\s*(?:<\\?xml[^>]*>\\s*)?<svg[\\s>].*");
    }
}
