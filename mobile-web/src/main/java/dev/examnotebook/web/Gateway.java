package dev.examnotebook.web;

import java.net.URI;
import java.util.Locale;

/** Keep Android URI, java.net.URI and Chromium on the same ASCII authority. */
final class Gateway {
    static String parse(String input, boolean debug) {
        if (input == null || input.length() > 300) return null;
        try {
            URI uri = URI.create(input);
            String host = uri.getHost();
            int port = uri.getPort();
            if (host == null || host.length() > 253 || host.endsWith(".") ||
                    !input.matches("(?i)https?://[a-z0-9.-]+(:[1-9][0-9]{0,4})?/?") ||
                    port == 0 || port > 65535) return null;
            host = host.toLowerCase(Locale.ROOT);
            for (String label : host.split("\\.")) if (label.length() > 63) return null;
            boolean secure = "https".equalsIgnoreCase(uri.getScheme());
            if (!secure && !(debug && host.equals("127.0.0.1") && port > 0)) return null;
            // Reject alternate numeric/hex spellings interpreted as IPv4 by Chromium.
            if (host.matches(".*(?:^|\\.)(?:[0-9]+|0x[0-9a-f]*)")) {
                if (!host.matches("(?:[0-9]{1,3}\\.){3}[0-9]{1,3}")) return null;
                for (String part : host.split("\\.")) {
                    if (Integer.parseInt(part) > 255 || part.length() > 1 && part.startsWith("0")) return null;
                }
            }
            return (secure ? "https://" : "http://") + host +
                    (port < 0 || port == (secure ? 443 : 80) ? "" : ":" + port);
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    static boolean allows(String origin, String url) {
        if (origin == null || url == null) return false;
        try {
            URI uri = URI.create(url);
            return origin.equalsIgnoreCase(uri.getScheme() + "://" + uri.getRawAuthority());
        } catch (IllegalArgumentException e) {
            return false;
        }
    }
}
