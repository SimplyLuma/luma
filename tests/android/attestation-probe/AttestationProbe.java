// SPDX-License-Identifier: Apache-2.0
package org.projectluma.androidattestationprobe;

import android.app.Instrumentation;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.cert.Certificate;
import java.security.cert.X509Certificate;
import java.security.spec.ECGenParameterSpec;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Generates an attested EC key in AndroidKeyStore and reports the chain root and
 * the key description (security level, root of trust, OS and patch levels).
 * Never uses device ID attestation and never sends anything off the device.
 */
public final class AttestationProbe extends Instrumentation {
    private static final String KEY_DESCRIPTION_OID = "1.3.6.1.4.1.11129.2.1.17";
    private static final String[] LEVELS = {"software", "tee", "strongbox"};
    private static final String[] BOOT_STATES = {"verified", "self_signed", "unverified", "failed"};

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        start();
    }

    @Override public void onStart() {
        JSONObject result = new JSONObject();
        int code = 0;
        try {
            PackageManager pm = getTargetContext().getPackageManager();
            result.put("fingerprint", Build.FINGERPRINT);
            result.put("sdk", Build.VERSION.SDK_INT);
            result.put("security_patch", Build.VERSION.SECURITY_PATCH);
            result.put("feature_hardware_keystore", pm.hasSystemFeature(PackageManager.FEATURE_HARDWARE_KEYSTORE));
            result.put("feature_strongbox", pm.hasSystemFeature(PackageManager.FEATURE_STRONGBOX_KEYSTORE));
            result.put("tee", attest("luma-probe-tee", false));
            if (pm.hasSystemFeature(PackageManager.FEATURE_STRONGBOX_KEYSTORE)) {
                result.put("strongbox", attest("luma-probe-strongbox", true));
            }
            code = -1;
        } catch (Throwable error) {
            try { result.put("error", error.toString()); } catch (Exception ignored) {}
        }
        Bundle report = new Bundle();
        report.putString("attestation_probe", result.toString());
        finish(code, report);
    }

    private static JSONObject attest(String alias, boolean strongBox) throws Exception {
        JSONObject out = new JSONObject();
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if (store.containsAlias(alias)) store.deleteEntry(alias);
        byte[] challenge = new byte[32];
        new SecureRandom().nextBytes(challenge);
        KeyGenParameterSpec.Builder spec = new KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_SHA256)
                .setAttestationChallenge(challenge);
        if (strongBox) spec.setIsStrongBoxBacked(true);
        try {
            KeyPairGenerator generator = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore");
            generator.initialize(spec.build());
            generator.generateKeyPair();
        } catch (Exception error) {
            out.put("error", error.toString());
            return out;
        }
        Certificate[] chain = store.getCertificateChain(alias);
        store.deleteEntry(alias);
        JSONArray certificates = new JSONArray();
        boolean signaturesValid = true;
        for (int i = 0; i < chain.length; i++) {
            X509Certificate certificate = (X509Certificate) chain[i];
            JSONObject entry = new JSONObject();
            entry.put("subject", certificate.getSubjectX500Principal().getName());
            entry.put("issuer", certificate.getIssuerX500Principal().getName());
            entry.put("public_key_sha256", hex(MessageDigest.getInstance("SHA-256")
                    .digest(certificate.getPublicKey().getEncoded())));
            try {
                X509Certificate issuer = (X509Certificate) chain[Math.min(i + 1, chain.length - 1)];
                certificate.verify(issuer.getPublicKey());
            } catch (Exception error) {
                signaturesValid = false;
                entry.put("verify_error", error.toString());
            }
            certificates.put(entry);
        }
        out.put("chain", certificates);
        out.put("chain_length", chain.length);
        out.put("signatures_valid", signaturesValid);
        String rootSubject = ((X509Certificate) chain[chain.length - 1]).getSubjectX500Principal().getName();
        out.put("root_class", rootSubject.contains("Software Attestation") ? "aosp_software"
                : rootSubject.contains("f92009e853b6b045") ? "google_hardware_rsa"
                : "other");
        byte[] extension = ((X509Certificate) chain[0]).getExtensionValue(KEY_DESCRIPTION_OID);
        if (extension != null) out.put("key_description", keyDescription(extension, challenge));
        return out;
    }

    // ── Minimal DER reader for the key description ──────────────────────────

    private static final class Der {
        final byte[] data; int position; final int end;
        Der(byte[] data, int start, int end) { this.data = data; this.position = start; this.end = end; }
        boolean more() { return position < end; }
        int[] next() { // returns {tagClass, constructed, tagNumber, valueStart, valueEnd}
            int first = data[position++] & 0xff;
            int tagClass = first >> 6, constructed = (first >> 5) & 1, number = first & 0x1f;
            if (number == 0x1f) {
                number = 0;
                int b;
                do { b = data[position++] & 0xff; number = (number << 7) | (b & 0x7f); } while ((b & 0x80) != 0);
            }
            int length = data[position++] & 0xff;
            if ((length & 0x80) != 0) {
                int count = length & 0x7f; length = 0;
                for (int i = 0; i < count; i++) length = (length << 8) | (data[position++] & 0xff);
            }
            int start = position;
            position += length;
            return new int[] {tagClass, constructed, number, start, start + length};
        }
    }

    private static long integer(byte[] data, int[] item) {
        long value = 0;
        for (int i = item[3]; i < item[4]; i++) value = (value << 8) | (data[i] & 0xff);
        return value;
    }

    private static JSONObject keyDescription(byte[] wrapped, byte[] challenge) throws Exception {
        Der outer = new Der(wrapped, 0, wrapped.length);
        int[] octets = outer.next(); // extension value is an OCTET STRING around the SEQUENCE
        Der top = new Der(wrapped, octets[3], octets[4]);
        int[] sequence = top.next();
        Der fields = new Der(wrapped, sequence[3], sequence[4]);
        JSONObject out = new JSONObject();
        out.put("attestation_version", integer(wrapped, fields.next()));
        out.put("attestation_security_level", LEVELS[(int) integer(wrapped, fields.next())]);
        out.put("keymint_version", integer(wrapped, fields.next()));
        out.put("keymint_security_level", LEVELS[(int) integer(wrapped, fields.next())]);
        int[] challengeItem = fields.next();
        byte[] seen = java.util.Arrays.copyOfRange(wrapped, challengeItem[3], challengeItem[4]);
        out.put("challenge_matches", java.util.Arrays.equals(seen, challenge));
        fields.next(); // uniqueId
        out.put("software_enforced", authorizations(wrapped, fields.next()));
        out.put("hardware_enforced", authorizations(wrapped, fields.next()));
        return out;
    }

    private static JSONObject authorizations(byte[] data, int[] list) throws Exception {
        JSONObject out = new JSONObject();
        Der items = new Der(data, list[3], list[4]);
        while (items.more()) {
            int[] tagged = items.next();
            Der inner = new Der(data, tagged[3], tagged[4]);
            switch (tagged[2]) {
                case 704: { // rootOfTrust
                    int[] sequence = inner.next();
                    Der root = new Der(data, sequence[3], sequence[4]);
                    int[] key = root.next();
                    JSONObject trust = new JSONObject();
                    trust.put("verified_boot_key_sha256", hex(MessageDigest.getInstance("SHA-256")
                            .digest(java.util.Arrays.copyOfRange(data, key[3], key[4]))));
                    trust.put("verified_boot_key_zero", allZero(data, key[3], key[4]));
                    trust.put("device_locked", integer(data, root.next()) != 0);
                    trust.put("verified_boot_state", BOOT_STATES[(int) integer(data, root.next())]);
                    out.put("root_of_trust", trust);
                    break;
                }
                case 705: out.put("os_version", integer(data, inner.next())); break;
                case 706: out.put("os_patch_level", integer(data, inner.next())); break;
                case 718: out.put("vendor_patch_level", integer(data, inner.next())); break;
                case 719: out.put("boot_patch_level", integer(data, inner.next())); break;
                default: break;
            }
        }
        return out;
    }

    private static boolean allZero(byte[] data, int start, int end) {
        for (int i = start; i < end; i++) if (data[i] != 0) return false;
        return true;
    }

    private static String hex(byte[] bytes) {
        StringBuilder out = new StringBuilder();
        for (byte b : bytes) out.append(String.format("%02x", b));
        return out.toString();
    }
}
