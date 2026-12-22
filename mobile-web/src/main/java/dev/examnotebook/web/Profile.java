package dev.examnotebook.web;

import java.io.IOException;
import java.nio.file.*;
import java.nio.file.attribute.BasicFileAttributes;

/** Only called before WebView initialization, after the previous process has exited. */
final class Profile {
    static void clear(Path data, Path cache) throws IOException {
        for (Path path : new Path[]{data.resolve("app_webview"), cache.resolve("WebView")}) {
            if (Files.notExists(path, LinkOption.NOFOLLOW_LINKS)) continue;
            // No FOLLOW_LINKS. Never traverse outside the container's own profile.
            Files.walkFileTree(path, new SimpleFileVisitor<Path>() {
                @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) throws IOException {
                    Files.delete(file);
                    return FileVisitResult.CONTINUE;
                }
                @Override public FileVisitResult postVisitDirectory(Path dir, IOException error) throws IOException {
                    if (error != null) throw error;
                    Files.delete(dir);
                    return FileVisitResult.CONTINUE;
                }
            });
            if (!Files.notExists(path, LinkOption.NOFOLLOW_LINKS)) throw new IOException();
        }
    }
}
