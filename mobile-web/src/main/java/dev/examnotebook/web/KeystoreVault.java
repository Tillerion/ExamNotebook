package dev.examnotebook.web;

import android.os.Build;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyPermanentlyInvalidatedException;
import android.security.keystore.KeyProperties;
import android.security.keystore.UserNotAuthenticatedException;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.InvalidKeyException;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.UnrecoverableKeyException;
import java.util.Arrays;
import java.util.Base64;
import java.util.Enumeration;
import javax.crypto.AEADBadTagException;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import java.util.HashMap;
import java.util.Map;

/**
 * Hardware/Keystore-backed AES-256-GCM DEK wrapper bound to a verified gateway identity.
 * Never persists raw DEK bytes to disk, SharedPreferences, WebView storage, or logs.
 */
final class KeystoreVault {
    static final int DEK_BYTES = 32;
    private static final String FILE_NAME = "keystore-vault.json";
    private static final String TMP_NAME = "keystore-vault.tmp";
    private static final String ALIAS_PREFIX = "exam_dek_";
    private static final int AUTH_WINDOW_SECONDS = 15;

    enum ErrorCode {
        DEVICE_NOT_SECURE,
        AUTH_REQUIRED,
        KEY_INVALIDATED,
        CRYPTO_ERROR
    }

    static final class VaultException extends Exception {
        final ErrorCode code;
        VaultException(ErrorCode code) {
            super(code.name());
            this.code = code;
        }
    }

    static final class Wrapped {
        final byte[] iv;
        final byte[] ciphertext;
        Wrapped(byte[] iv, byte[] ciphertext) {
            this.iv = iv;
            this.ciphertext = ciphertext;
        }
    }

    interface Backend {
        Wrapped wrap(String alias, byte[] plaintext, byte[] aad) throws VaultException;
        byte[] unwrap(String alias, byte[] iv, byte[] ciphertext, byte[] aad) throws VaultException;
        void deleteKey(String alias);
        void deleteAllPrefixed(String prefix);
        boolean hasKey(String alias);
    }

    static final class Binding {
        final String origin;
        final String accountId;
        final String accountGeneration;
        final String workspaceId;
        final String readerOwner;
        final String alias;

        Binding(String origin, String accountId, String accountGeneration,
                String workspaceId, String readerOwner, boolean debug) {
            String canonical = Gateway.parse(origin, debug);
            if (canonical == null || !canonical.equals(origin))
                throw new IllegalArgumentException("origin");
            if (accountId == null || !accountId.matches("^[a-z][a-z0-9_-]{0,31}$"))
                throw new IllegalArgumentException("account_id");
            if (accountGeneration == null || !accountGeneration.matches("^[0-9a-f]{32}$"))
                throw new IllegalArgumentException("account_generation");
            if (workspaceId == null || !workspaceId.matches("^[0-9a-f]{64}$"))
                throw new IllegalArgumentException("workspace_id");
            if (readerOwner == null || !readerOwner.matches("^[0-9a-f]{64}\\.[0-9a-fA-F-]{36}$"))
                throw new IllegalArgumentException("reader_owner");
            String prefix = expectedOwnerPrefix(canonical, accountId, workspaceId);
            if (!readerOwner.startsWith(prefix + "."))
                throw new IllegalArgumentException("owner_mismatch");
            this.origin = canonical;
            this.accountId = accountId;
            this.accountGeneration = accountGeneration;
            this.workspaceId = workspaceId;
            this.readerOwner = readerOwner;
            this.alias = ALIAS_PREFIX + sha256Hex(
                    canonical + "|" + accountId + "|" + accountGeneration + "|" + workspaceId + "|" + readerOwner
            ).substring(0, 24);
        }

        byte[] aad() {
            return ("examnotebook-android-dek-v1|" + origin + "|" + accountId + "|"
                    + accountGeneration + "|" + workspaceId + "|" + readerOwner)
                    .getBytes(StandardCharsets.UTF_8);
        }

        boolean matches(Record record) {
            return record != null
                    && origin.equals(record.origin)
                    && accountId.equals(record.accountId)
                    && accountGeneration.equals(record.accountGeneration)
                    && workspaceId.equals(record.workspaceId)
                    && readerOwner.equals(record.readerOwner)
                    && alias.equals(record.alias);
        }

        static String expectedOwnerPrefix(String origin, String accountId, String workspaceId) {
            // Must match frontend readerSession.ts: SHA256(JSON.stringify([origin, account_id, workspace_id]))
            // All three fields are strictly validated ASCII without quotes, backslashes, or control chars.
            String tuple = "[\"" + origin + "\",\"" + accountId + "\",\"" + workspaceId + "\"]";
            return sha256Hex(tuple);
        }
    }

    static final class Record {
        final String origin;
        final String accountId;
        final String accountGeneration;
        final String workspaceId;
        final String readerOwner;
        final String alias;
        final byte[] iv;
        final byte[] ciphertext;

        Record(String origin, String accountId, String accountGeneration, String workspaceId,
               String readerOwner, String alias, byte[] iv, byte[] ciphertext) {
            this.origin = origin;
            this.accountId = accountId;
            this.accountGeneration = accountGeneration;
            this.workspaceId = workspaceId;
            this.readerOwner = readerOwner;
            this.alias = alias;
            this.iv = iv;
            this.ciphertext = ciphertext;
        }
    }

    static final class AndroidBackend implements Backend {
        private static final String STORE = "AndroidKeyStore";

        private KeyStore store() throws Exception {
            KeyStore ks = KeyStore.getInstance(STORE);
            ks.load(null);
            return ks;
        }

        private SecretKey createKey(String alias) throws Exception {
            KeyGenerator gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE);
            KeyGenParameterSpec.Builder spec = new KeyGenParameterSpec.Builder(
                    alias, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                    .setKeySize(256)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .setRandomizedEncryptionRequired(true)
                    .setUserAuthenticationRequired(true);
            if (Build.VERSION.SDK_INT >= 30) {
                spec.setUserAuthenticationParameters(
                        AUTH_WINDOW_SECONDS,
                        KeyProperties.AUTH_BIOMETRIC_STRONG | KeyProperties.AUTH_DEVICE_CREDENTIAL);
            } else {
                spec.setUserAuthenticationValidityDurationSeconds(AUTH_WINDOW_SECONDS);
            }
            gen.init(spec.build());
            return gen.generateKey();
        }

        @Override public Wrapped wrap(String alias, byte[] plaintext, byte[] aad) throws VaultException {
            try {
                deleteKey(alias);
                SecretKey key = createKey(alias);
                Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
                cipher.init(Cipher.ENCRYPT_MODE, key);
                cipher.updateAAD(aad);
                byte[] ct = cipher.doFinal(plaintext);
                return new Wrapped(cipher.getIV(), ct);
            } catch (Exception error) {
                deleteKey(alias);
                throw classify(error);
            }
        }

        @Override public byte[] unwrap(String alias, byte[] iv, byte[] ciphertext, byte[] aad) throws VaultException {
            try {
                KeyStore ks = store();
                KeyStore.Entry entry = ks.getEntry(alias, null);
                if (!(entry instanceof KeyStore.SecretKeyEntry)) {
                    throw new VaultException(ErrorCode.KEY_INVALIDATED);
                }
                SecretKey key = ((KeyStore.SecretKeyEntry) entry).getSecretKey();
                Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
                cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, iv));
                cipher.updateAAD(aad);
                return cipher.doFinal(ciphertext);
            } catch (VaultException error) {
                throw error;
            } catch (Exception error) {
                throw classify(error);
            }
        }

        @Override public void deleteKey(String alias) {
            if (alias == null || alias.isEmpty()) return;
            try {
                KeyStore ks = store();
                if (ks.containsAlias(alias)) ks.deleteEntry(alias);
            } catch (Exception ignored) { }
        }

        @Override public void deleteAllPrefixed(String prefix) {
            try {
                KeyStore ks = store();
                Enumeration<String> aliases = ks.aliases();
                while (aliases.hasMoreElements()) {
                    String name = aliases.nextElement();
                    if (name != null && name.startsWith(prefix)) ks.deleteEntry(name);
                }
            } catch (Exception ignored) { }
        }

        @Override public boolean hasKey(String alias) {
            if (alias == null || alias.isEmpty()) return false;
            try {
                return store().containsAlias(alias);
            } catch (Exception error) {
                return false;
            }
        }

        private static VaultException classify(Exception error) {
            if (error instanceof UserNotAuthenticatedException) {
                return new VaultException(ErrorCode.AUTH_REQUIRED);
            }
            if (error instanceof KeyPermanentlyInvalidatedException
                    || error instanceof UnrecoverableKeyException
                    || error instanceof AEADBadTagException
                    || error instanceof InvalidKeyException) {
                return new VaultException(ErrorCode.KEY_INVALIDATED);
            }
            return new VaultException(ErrorCode.CRYPTO_ERROR);
        }
    }

    private final File directory;
    private final Backend backend;
    private final boolean debug;
    private final SecureRandom random = new SecureRandom();

    KeystoreVault(File directory, Backend backend, boolean debug) {
        this.directory = directory;
        this.backend = backend;
        this.debug = debug;
    }

    synchronized Record load() {
        File file = new File(directory, FILE_NAME);
        if (!file.isFile() || file.length() > 8192) return null;
        try {
            String text = new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
            Map<String, String> obj = parseFlatJson(text);
            if (!"1".equals(obj.get("version"))) return null;
            String origin = obj.get("origin");
            String accountId = obj.get("account_id");
            String accountGeneration = obj.get("account_generation");
            String workspaceId = obj.get("workspace_id");
            String readerOwner = obj.get("reader_owner");
            String alias = obj.get("alias");
            String ivB64 = obj.get("iv");
            String ctB64 = obj.get("ciphertext");
            if (ivB64 == null || ctB64 == null) return null;
            byte[] iv = Base64.getDecoder().decode(ivB64);
            byte[] ciphertext = Base64.getDecoder().decode(ctB64);
            if (iv.length != 12 || ciphertext.length < DEK_BYTES + 16 || ciphertext.length > 256)
                return null;
            Binding verified = new Binding(origin, accountId, accountGeneration, workspaceId, readerOwner, debug);
            if (!verified.alias.equals(alias)) return null;
            return new Record(origin, accountId, accountGeneration, workspaceId, readerOwner, alias, iv, ciphertext);
        } catch (Exception corrupt) {
            return null;
        }
    }

    synchronized boolean hasBindingFor(String origin) {
        Record record = load();
        return record != null && origin != null && origin.equals(record.origin) && backend.hasKey(record.alias);
    }

    synchronized String boundOwnerFor(String origin) {
        Record record = load();
        if (record == null || origin == null || !origin.equals(record.origin) || !backend.hasKey(record.alias))
            return null;
        return record.readerOwner;
    }

    synchronized byte[] createAndWrap(Binding binding) throws VaultException {
        destroyAll();
        byte[] dek = new byte[DEK_BYTES];
        random.nextBytes(dek);
        try {
            Wrapped wrapped = backend.wrap(binding.alias, dek, binding.aad());
            writeRecord(binding, wrapped);
            return dek;
        } catch (VaultException error) {
            Arrays.fill(dek, (byte) 0);
            if (error.code == ErrorCode.KEY_INVALIDATED) destroyAll();
            throw error;
        } catch (Exception error) {
            Arrays.fill(dek, (byte) 0);
            destroyAll();
            throw new VaultException(ErrorCode.CRYPTO_ERROR);
        }
    }

    synchronized byte[] unwrapMatching(Binding binding) throws VaultException {
        Record record = load();
        if (record == null) return null;
        if (!binding.matches(record)) {
            destroyAll();
            return null;
        }
        return unwrapRecord(record, binding.aad());
    }

    synchronized byte[] unwrapForOffline(String expectedOrigin) throws VaultException {
        Record record = load();
        if (record == null || expectedOrigin == null || !expectedOrigin.equals(record.origin))
            return null;
        Binding binding = new Binding(record.origin, record.accountId, record.accountGeneration,
                record.workspaceId, record.readerOwner, debug);
        return unwrapRecord(record, binding.aad());
    }

    private byte[] unwrapRecord(Record record, byte[] aad) throws VaultException {
        try {
            byte[] dek = backend.unwrap(record.alias, record.iv, record.ciphertext, aad);
            if (dek == null || dek.length != DEK_BYTES) {
                if (dek != null) Arrays.fill(dek, (byte) 0);
                destroyAll();
                throw new VaultException(ErrorCode.KEY_INVALIDATED);
            }
            return dek;
        } catch (VaultException error) {
            if (error.code == ErrorCode.KEY_INVALIDATED) destroyAll();
            throw error;
        }
    }

    synchronized void destroyAll() {
        Record record = load();
        if (record != null) backend.deleteKey(record.alias);
        backend.deleteAllPrefixed(ALIAS_PREFIX);
        deleteQuietly(new File(directory, FILE_NAME));
        deleteQuietly(new File(directory, TMP_NAME));
    }

    private void writeRecord(Binding binding, Wrapped wrapped) throws IOException {
        if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("dir");
        String json = "{"
                + "\"version\":\"1\","
                + "\"origin\":\"" + binding.origin + "\","
                + "\"account_id\":\"" + binding.accountId + "\","
                + "\"account_generation\":\"" + binding.accountGeneration + "\","
                + "\"workspace_id\":\"" + binding.workspaceId + "\","
                + "\"reader_owner\":\"" + binding.readerOwner + "\","
                + "\"alias\":\"" + binding.alias + "\","
                + "\"iv\":\"" + Base64.getEncoder().encodeToString(wrapped.iv) + "\","
                + "\"ciphertext\":\"" + Base64.getEncoder().encodeToString(wrapped.ciphertext) + "\""
                + "}";
        File tmp = new File(directory, TMP_NAME);
        File target = new File(directory, FILE_NAME);
        try (FileOutputStream out = new FileOutputStream(tmp)) {
            out.write(json.getBytes(StandardCharsets.UTF_8));
            out.getFD().sync();
        }
        Files.move(tmp.toPath(), target.toPath(), StandardCopyOption.REPLACE_EXISTING);
    }

    static Map<String, String> parseFlatJson(String text) {
        if (text == null) throw new IllegalArgumentException("null");
        String s = text.trim();
        if (s.length() < 2 || s.charAt(0) != '{' || s.charAt(s.length() - 1) != '}')
            throw new IllegalArgumentException("object");
        Map<String, String> out = new HashMap<>();
        int i = 1, end = s.length() - 1;
        while (i < end) {
            while (i < end && Character.isWhitespace(s.charAt(i))) i++;
            if (i >= end) break;
            if (s.charAt(i) != '"') throw new IllegalArgumentException("key");
            int[] next = new int[1];
            String key = readJsonString(s, i, end, next);
            i = next[0];
            while (i < end && Character.isWhitespace(s.charAt(i))) i++;
            if (i >= end || s.charAt(i) != ':') throw new IllegalArgumentException("colon");
            i++;
            while (i < end && Character.isWhitespace(s.charAt(i))) i++;
            if (i >= end || s.charAt(i) != '"') throw new IllegalArgumentException("value");
            String value = readJsonString(s, i, end, next);
            i = next[0];
            if (out.put(key, value) != null) throw new IllegalArgumentException("dup");
            while (i < end && Character.isWhitespace(s.charAt(i))) i++;
            if (i < end) {
                if (s.charAt(i) != ',') throw new IllegalArgumentException("comma");
                i++;
            }
        }
        return out;
    }

    private static String readJsonString(String s, int start, int end, int[] nextOut) {
        StringBuilder sb = new StringBuilder();
        int i = start + 1;
        while (i < end) {
            char c = s.charAt(i++);
            if (c == '"') {
                nextOut[0] = i;
                return sb.toString();
            }
            if (c < 0x20) throw new IllegalArgumentException("ctrl");
            if (c == '\\') {
                if (i >= end) throw new IllegalArgumentException("esc");
                char e = s.charAt(i++);
                if (e == '"' || e == '\\' || e == '/') sb.append(e);
                else throw new IllegalArgumentException("esc");
            } else {
                sb.append(c);
            }
        }
        throw new IllegalArgumentException("unterminated");
    }

    private static void deleteQuietly(File file) {
        try {
            Files.deleteIfExists(file.toPath());
        } catch (IOException ignored) { }
    }

    static String sha256Hex(String input) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256")
                    .digest(input.getBytes(StandardCharsets.UTF_8));
            StringBuilder out = new StringBuilder(digest.length * 2);
            for (byte b : digest) {
                out.append(Character.forDigit((b >>> 4) & 0xf, 16));
                out.append(Character.forDigit(b & 0xf, 16));
            }
            return out.toString();
        } catch (Exception impossible) {
            throw new IllegalStateException(impossible);
        }
    }
}
