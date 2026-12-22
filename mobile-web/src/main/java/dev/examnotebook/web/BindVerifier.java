package dev.examnotebook.web;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Map;

/**
 * Direct native one-time binding verifier.
 * Connects strictly to the bound HTTPS pure origin without redirects, cookies, or Bearer tokens.
 */
final class BindVerifier {
    static final String VERIFY_PATH = "/auth/android-bind/verify";
    private static final int MAX_RESPONSE_BYTES = 4096;

    static final class VerifyException extends IOException {
        final int status;
        VerifyException(int status, String code) {
            super(code);
            this.status = status;
        }
    }

    static final class VerifiedIdentity {
        final String origin;
        final String accountId;
        final String accountGeneration;
        final String workspaceId;

        VerifiedIdentity(String origin, String accountId, String accountGeneration,
                         String workspaceId, boolean debug) {
            String canonical = Gateway.parse(origin, debug);
            if (canonical == null || !canonical.equals(origin))
                throw new IllegalArgumentException("origin");
            if (accountId == null || !accountId.matches("^[a-z][a-z0-9_-]{0,31}$"))
                throw new IllegalArgumentException("account_id");
            if (accountGeneration == null || !accountGeneration.matches("^[0-9a-f]{32}$"))
                throw new IllegalArgumentException("account_generation");
            if (workspaceId == null || !workspaceId.matches("^[0-9a-f]{64}$"))
                throw new IllegalArgumentException("workspace_id");
            this.origin = canonical;
            this.accountId = accountId;
            this.accountGeneration = accountGeneration;
            this.workspaceId = workspaceId;
        }
    }

    interface Client {
        VerifiedIdentity verify(String boundOrigin, String code, String challenge) throws IOException;
    }

    static final class GatewayClient implements Client {
        private final boolean debug;

        GatewayClient(boolean debug) {
            this.debug = debug;
        }

        @Override
        public VerifiedIdentity verify(String boundOrigin, String code, String challenge) throws IOException {
            String canonical = Gateway.parse(boundOrigin, debug);
            if (canonical == null || !canonical.equals(boundOrigin))
                throw new VerifyException(400, "INVALID_ORIGIN");
            if (code == null || !code.matches("^[A-Za-z0-9_-]{32,128}$"))
                throw new VerifyException(400, "INVALID_CODE");
            if (challenge == null || !challenge.matches("^[A-Za-z0-9_-]{32,128}$"))
                throw new VerifyException(400, "INVALID_CHALLENGE");

            HttpURLConnection conn = (HttpURLConnection) new URL(canonical + VERIFY_PATH).openConnection();
            try {
                conn.setInstanceFollowRedirects(false);
                conn.setUseCaches(false);
                conn.setConnectTimeout(8000);
                conn.setReadTimeout(8000);
                conn.setRequestMethod("POST");
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                conn.setRequestProperty("Accept", "application/json");
                String payload = "{\"code\":\"" + code + "\",\"challenge\":\"" + challenge + "\"}";
                byte[] body = payload.getBytes(StandardCharsets.UTF_8);
                conn.setFixedLengthStreamingMode(body.length);
                try (OutputStream out = conn.getOutputStream()) {
                    out.write(body);
                }
                int status = conn.getResponseCode();
                if (status != 200) {
                    throw new VerifyException(status, status >= 300 && status < 400
                            ? "REDIRECT_REJECTED"
                            : status == 403 ? "FORBIDDEN" : "VERIFY_FAILED");
                }
                byte[] bytes = readBounded(conn.getInputStream());
                Map<String, String> response = KeystoreVault.parseFlatJson(new String(bytes, StandardCharsets.UTF_8));
                String returnedOrigin = response.get("origin");
                if (!canonical.equals(returnedOrigin)) {
                    throw new VerifyException(403, "ORIGIN_MISMATCH");
                }
                return new VerifiedIdentity(
                        returnedOrigin,
                        response.get("account_id"),
                        response.get("account_generation"),
                        response.get("workspace_id"),
                        debug);
            } catch (VerifyException error) {
                throw error;
            } catch (Exception error) {
                throw new VerifyException(0, "VERIFY_ERROR");
            } finally {
                conn.disconnect();
            }
        }

        private static byte[] readBounded(InputStream input) throws IOException {
            if (input == null) throw new VerifyException(0, "EMPTY_BODY");
            try (InputStream stream = input) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buf = new byte[1024];
                int read;
                while ((read = stream.read(buf)) != -1) {
                    if (out.size() + read > MAX_RESPONSE_BYTES)
                        throw new VerifyException(413, "RESPONSE_TOO_LARGE");
                    out.write(buf, 0, read);
                }
                return out.toByteArray();
            }
        }
    }
}
