package dev.examnotebook.web;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Base64;
import java.util.HashMap;
import java.util.Map;
import javax.crypto.AEADBadTagException;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;
import static org.junit.Assert.*;

public class KeystoreVaultTest {
    @Rule public final TemporaryFolder tmp = new TemporaryFolder();

    private static final String ORIGIN_A = "https://a.example:8443";
    private static final String ORIGIN_B = "https://b.example:8443";
    private static final String GEN_1 = "11111111111111111111111111111111";
    private static final String GEN_2 = "22222222222222222222222222222222";
    private static final String WS_1 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    private static final String WS_2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    private static final String UUID_1 = "12345678-1234-4123-8123-1234567890ab";

    static final class MemoryAesBackend implements KeystoreVault.Backend {
        final Map<String, SecretKey> keys = new HashMap<>();
        final SecureRandom random = new SecureRandom();
        boolean simulateInvalidated;

        @Override
        public KeystoreVault.Wrapped wrap(String alias, byte[] plaintext, byte[] aad) throws KeystoreVault.VaultException {
            if (simulateInvalidated) throw new KeystoreVault.VaultException(KeystoreVault.ErrorCode.KEY_INVALIDATED);
            try {
                KeyGenerator gen = KeyGenerator.getInstance("AES");
                gen.init(256, random);
                SecretKey key = gen.generateKey();
                byte[] iv = new byte[12];
                random.nextBytes(iv);
                Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
                cipher.init(Cipher.ENCRYPT_MODE, key, new GCMParameterSpec(128, iv));
                cipher.updateAAD(aad);
                byte[] ct = cipher.doFinal(plaintext);
                keys.put(alias, key);
                return new KeystoreVault.Wrapped(iv, ct);
            } catch (Exception e) {
                throw new KeystoreVault.VaultException(KeystoreVault.ErrorCode.CRYPTO_ERROR);
            }
        }

        @Override
        public byte[] unwrap(String alias, byte[] iv, byte[] ciphertext, byte[] aad) throws KeystoreVault.VaultException {
            if (simulateInvalidated) throw new KeystoreVault.VaultException(KeystoreVault.ErrorCode.KEY_INVALIDATED);
            SecretKey key = keys.get(alias);
            if (key == null) throw new KeystoreVault.VaultException(KeystoreVault.ErrorCode.KEY_INVALIDATED);
            try {
                Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
                cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, iv));
                cipher.updateAAD(aad);
                return cipher.doFinal(ciphertext);
            } catch (AEADBadTagException e) {
                throw new KeystoreVault.VaultException(KeystoreVault.ErrorCode.KEY_INVALIDATED);
            } catch (Exception e) {
                throw new KeystoreVault.VaultException(KeystoreVault.ErrorCode.CRYPTO_ERROR);
            }
        }

        @Override public void deleteKey(String alias) { keys.remove(alias); }
        @Override public void deleteAllPrefixed(String prefix) {
            keys.keySet().removeIf(k -> k.startsWith(prefix));
        }
        @Override public boolean hasKey(String alias) { return keys.containsKey(alias); }
    }

    private static String ownerFor(String origin, String account, String ws) {
        return KeystoreVault.Binding.expectedOwnerPrefix(origin, account, ws) + "." + UUID_1;
    }

    @Test public void wrapUnwrapRoundTripAndNoPlaintextOnDisk() throws Exception {
        MemoryAesBackend backend = new MemoryAesBackend();
        File dir = tmp.newFolder("vault");
        KeystoreVault vault = new KeystoreVault(dir, backend, false);
        String owner = ownerFor(ORIGIN_A, "alice", WS_1);
        KeystoreVault.Binding binding = new KeystoreVault.Binding(ORIGIN_A, "alice", GEN_1, WS_1, owner, false);

        byte[] created = vault.createAndWrap(binding);
        assertEquals(32, created.length);
        assertTrue(vault.hasBindingFor(ORIGIN_A));
        assertFalse(vault.hasBindingFor(ORIGIN_B));
        assertEquals(owner, vault.boundOwnerFor(ORIGIN_A));

        String rawDisk = new String(Files.readAllBytes(new File(dir, "keystore-vault.json").toPath()), StandardCharsets.UTF_8);
        assertFalse(rawDisk.contains(Base64.getEncoder().encodeToString(created)));
        assertFalse(rawDisk.contains(Base64.getUrlEncoder().withoutPadding().encodeToString(created)));

        byte[] unwrapped = vault.unwrapMatching(binding);
        assertArrayEquals(created, unwrapped);

        byte[] offline = vault.unwrapForOffline(ORIGIN_A);
        assertArrayEquals(created, offline);
        assertNull(vault.unwrapForOffline(ORIGIN_B));
    }

    @Test public void rejectsForgedOwnerOrReleaseHttpOrigin() {
        String validOwner = ownerFor(ORIGIN_A, "alice", WS_1);
        assertThrows(IllegalArgumentException.class, () ->
                new KeystoreVault.Binding("http://127.0.0.1:8443", "alice", GEN_1, WS_1,
                        ownerFor("http://127.0.0.1:8443", "alice", WS_1), false));
        assertThrows(IllegalArgumentException.class, () ->
                new KeystoreVault.Binding(ORIGIN_A, "bob", GEN_1, WS_1, validOwner, false));
        assertThrows(IllegalArgumentException.class, () ->
                new KeystoreVault.Binding(ORIGIN_A, "alice", GEN_1, WS_2, validOwner, false));
        assertThrows(IllegalArgumentException.class, () ->
                new KeystoreVault.Binding(ORIGIN_B, "alice", GEN_1, WS_1, validOwner, false));
    }

    @Test public void generationOrWorkspaceChangeDestroysOldKey() throws Exception {
        MemoryAesBackend backend = new MemoryAesBackend();
        File dir = tmp.newFolder("vault2");
        KeystoreVault vault = new KeystoreVault(dir, backend, false);
        String owner1 = ownerFor(ORIGIN_A, "alice", WS_1);
        KeystoreVault.Binding b1 = new KeystoreVault.Binding(ORIGIN_A, "alice", GEN_1, WS_1, owner1, false);
        byte[] dek1 = vault.createAndWrap(b1);
        assertEquals(1, backend.keys.size());

        // Account generation rotated (password change / revoke).
        KeystoreVault.Binding bGen2 = new KeystoreVault.Binding(ORIGIN_A, "alice", GEN_2, WS_1, owner1, false);
        assertNull(vault.unwrapMatching(bGen2));
        assertEquals(0, backend.keys.size());
        assertFalse(vault.hasBindingFor(ORIGIN_A));

        // Re-create then change workspace.
        vault.createAndWrap(bGen2);
        String owner2 = ownerFor(ORIGIN_A, "alice", WS_2);
        KeystoreVault.Binding bWs2 = new KeystoreVault.Binding(ORIGIN_A, "alice", GEN_2, WS_2, owner2, false);
        assertNull(vault.unwrapMatching(bWs2));
        assertEquals(0, backend.keys.size());
        byte[] dek2 = vault.createAndWrap(bWs2);
        assertFalse(Arrays.equals(dek1, dek2));
    }

    @Test public void invalidatedKeyCleansUpGracefullyAndAadDetectsTamper() throws Exception {
        MemoryAesBackend backend = new MemoryAesBackend();
        File dir = tmp.newFolder("vault3");
        KeystoreVault vault = new KeystoreVault(dir, backend, false);
        String owner = ownerFor(ORIGIN_A, "alice", WS_1);
        KeystoreVault.Binding binding = new KeystoreVault.Binding(ORIGIN_A, "alice", GEN_1, WS_1, owner, false);
        vault.createAndWrap(binding);

        // Simulate Android KeyPermanentlyInvalidatedException (e.g. lockscreen reset).
        backend.simulateInvalidated = true;
        try {
            vault.unwrapForOffline(ORIGIN_A);
            fail("Expected KEY_INVALIDATED");
        } catch (KeystoreVault.VaultException e) {
            assertEquals(KeystoreVault.ErrorCode.KEY_INVALIDATED, e.code);
        }
        assertEquals(0, backend.keys.size());
        assertFalse(new File(dir, "keystore-vault.json").exists());

        // Recreate and tamper ciphertext byte on disk -> AEADBadTagException -> KEY_INVALIDATED + cleanup.
        backend.simulateInvalidated = false;
        vault.createAndWrap(binding);
        File file = new File(dir, "keystore-vault.json");
        String diskText = new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
        Map<String, String> parsed = KeystoreVault.parseFlatJson(diskText);
        byte[] ct = Base64.getDecoder().decode(parsed.get("ciphertext"));
        ct[0] ^= 0x55;
        String tampered = diskText.replace(parsed.get("ciphertext"), Base64.getEncoder().encodeToString(ct));
        Files.write(file.toPath(), tampered.getBytes(StandardCharsets.UTF_8));
        try {
            vault.unwrapForOffline(ORIGIN_A);
            fail("Expected tampered ciphertext rejection");
        } catch (KeystoreVault.VaultException e) {
            assertEquals(KeystoreVault.ErrorCode.KEY_INVALIDATED, e.code);
        }
        assertEquals(0, backend.keys.size());
        assertFalse(file.exists());
    }
}
