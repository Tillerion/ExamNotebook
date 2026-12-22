package dev.examnotebook.web;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.Test;
import static org.junit.Assert.*;

public class BindVerifierTest {
    private static final String CODE = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcdef";
    private static final String CHALLENGE = "0123456789abcdef0123456789abcdef0123456789ab";
    private static final String GEN = "11111111111111111111111111111111";
    private static final String WS = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

    @Test public void verifiesDirectlyWithoutCookiesOrRedirects() throws Exception {
        AtomicReference<String> mode = new AtomicReference<>("ok");
        AtomicBoolean running = new AtomicBoolean(true);
        AtomicReference<Throwable> serverFailure = new AtomicReference<>();
        ServerSocket server = new ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"));
        int port = server.getLocalPort();
        String origin = "http://127.0.0.1:" + port;

        Thread worker = new Thread(() -> {
            while (running.get()) {
                try (Socket socket = server.accept()) {
                    BufferedReader reader = new BufferedReader(
                            new InputStreamReader(socket.getInputStream(), StandardCharsets.UTF_8));
                    String requestLine = reader.readLine();
                    if (requestLine == null) continue;
                    assertEquals("POST " + BindVerifier.VERIFY_PATH + " HTTP/1.1", requestLine);
                    Map<String, String> headers = new HashMap<>();
                    String line;
                    int contentLength = 0;
                    while ((line = reader.readLine()) != null && !line.isEmpty()) {
                        int idx = line.indexOf(':');
                        if (idx > 0) {
                            String k = line.substring(0, idx).trim().toLowerCase(Locale.ROOT);
                            String v = line.substring(idx + 1).trim();
                            headers.put(k, v);
                            if ("content-length".equals(k)) contentLength = Integer.parseInt(v);
                        }
                    }
                    char[] reqChars = new char[contentLength];
                    int offset = 0;
                    while (offset < contentLength) {
                        int r = reader.read(reqChars, offset, contentLength - offset);
                        if (r < 0) break;
                        offset += r;
                    }
                    assertFalse(headers.containsKey("cookie"));
                    assertFalse(headers.containsKey("authorization"));
                    assertFalse(headers.containsKey("origin"));
                    assertFalse(headers.containsKey("sec-fetch-site"));
                    assertFalse(headers.containsKey("x-exam-session"));

                    OutputStream out = socket.getOutputStream();
                    String m = mode.get();
                    if ("redirect".equals(m)) {
                        String resp = "HTTP/1.1 302 Found\r\nLocation: https://evil.example/steal\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
                        out.write(resp.getBytes(StandardCharsets.US_ASCII));
                    } else if ("forbidden".equals(m)) {
                        String resp = "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
                        out.write(resp.getBytes(StandardCharsets.US_ASCII));
                    } else if ("unauth".equals(m)) {
                        String resp = "HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
                        out.write(resp.getBytes(StandardCharsets.US_ASCII));
                    } else {
                        byte[] body;
                        if ("oversized".equals(m)) {
                            body = new byte[5000];
                            java.util.Arrays.fill(body, (byte) 'a');
                        } else {
                            String retOrigin = "wrong-origin".equals(m) ? "https://other.example" : origin;
                            String json = "{\"origin\":\"" + retOrigin + "\",\"account_id\":\"alice\","
                                    + "\"account_generation\":\"" + GEN + "\",\"workspace_id\":\"" + WS + "\"}";
                            body = json.getBytes(StandardCharsets.UTF_8);
                        }
                        String head = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                                + body.length + "\r\nConnection: close\r\n\r\n";
                        out.write(head.getBytes(StandardCharsets.US_ASCII));
                        out.write(body);
                    }
                    out.flush();
                } catch (Throwable error) {
                    if (running.get()) serverFailure.set(error);
                }
            }
        });
        worker.setDaemon(true);
        worker.start();
        try {
            BindVerifier.GatewayClient releaseClient = new BindVerifier.GatewayClient(false);
            assertThrows(BindVerifier.VerifyException.class,
                    () -> releaseClient.verify(origin, CODE, CHALLENGE));
            assertThrows(BindVerifier.VerifyException.class,
                    () -> releaseClient.verify("https://a.example/arbitrary", CODE, CHALLENGE));

            BindVerifier.GatewayClient debugClient = new BindVerifier.GatewayClient(true);
            BindVerifier.VerifiedIdentity id = debugClient.verify(origin, CODE, CHALLENGE);
            assertEquals(origin, id.origin);
            assertEquals("alice", id.accountId);
            assertEquals(GEN, id.accountGeneration);
            assertEquals(WS, id.workspaceId);

            mode.set("redirect");
            try {
                debugClient.verify(origin, CODE, CHALLENGE);
                fail("Expected redirect rejection");
            } catch (BindVerifier.VerifyException e) {
                assertEquals(302, e.status);
                assertEquals("REDIRECT_REJECTED", e.getMessage());
            }

            mode.set("forbidden");
            try {
                debugClient.verify(origin, CODE, CHALLENGE);
                fail("Expected 403 rejection");
            } catch (BindVerifier.VerifyException e) {
                assertEquals(403, e.status);
            }

            mode.set("unauth");
            try {
                debugClient.verify(origin, CODE, CHALLENGE);
                fail("Expected 401 rejection");
            } catch (BindVerifier.VerifyException e) {
                assertEquals(401, e.status);
            }

            mode.set("wrong-origin");
            try {
                debugClient.verify(origin, CODE, CHALLENGE);
                fail("Expected origin mismatch rejection");
            } catch (BindVerifier.VerifyException e) {
                assertEquals("ORIGIN_MISMATCH", e.getMessage());
            }

            mode.set("oversized");
            try {
                debugClient.verify(origin, CODE, CHALLENGE);
                fail("Expected oversized rejection");
            } catch (BindVerifier.VerifyException e) {
                assertEquals(413, e.status);
            }
            assertNull(serverFailure.get());
        } finally {
            running.set(false);
            server.close();
        }
    }
}
