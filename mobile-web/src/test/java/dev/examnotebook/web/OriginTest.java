package dev.examnotebook.web;

import org.junit.Test;
import java.nio.file.*;
import static org.junit.Assert.*;

public class OriginTest {
    @Test public void onlyExactOrigins() {
        String a = Gateway.parse("HTTPS://A.example:443/", false);
        assertEquals("https://a.example", a);
        assertEquals("https://a.example:9443", Gateway.parse("https://a.example:9443", false));
        assertTrue(Gateway.allows(a, a + "/reader?x=1#section"));
        for (String input : new String[]{null, "", "javascript:void(0)", "content://provider/path",
                "https://127.1", "https://0x7f000001", "https://127.00.0.1", "https://a..b",
                "https://a.example:0", "https://a.example:65536", a + ":", a + "/path", a + "//",
                a + "#", a + "?", a + "@evil.test", "https://@a.example", "https://a.example%2f",
                "http://127.0.0.1:18763", "http://a.example", "https://a.example\\@evil.test"}) {
            assertNull(input, Gateway.parse(input, false));
        }
        for (String input : new String[]{null, "file:///x", a + "@evil.test", a + ".evil.test/", a + ":42/"})
            assertFalse(Gateway.allows(a, input));
        assertNotNull(Gateway.parse("http://127.0.0.1:18763", true));
        assertNull(Gateway.parse("http://other.test:18763", true));
    }

    @Test public void returningToAPurgesBothProfiles() throws Exception {
        Path root = Files.createTempDirectory("profile");
        for (String site : new String[]{"A", "B", "A"}) {
            Profile.clear(root, root.resolve("cache"));
            for (String file : new String[]{"app_webview/Default/Cookies", "app_webview/Default/IndexedDB/db",
                    "app_webview/Default/Service Worker/CacheStorage/key", "cache/WebView/http"}) {
                Path entry = root.resolve(file);
                assertFalse(Files.exists(entry));
                Files.createDirectories(entry.getParent());
                Files.write(entry, site.getBytes());
            }
        }
        Profile.clear(root, root.resolve("cache"));
        Files.delete(root.resolve("cache"));
        Files.delete(root);
    }
}
