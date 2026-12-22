package dev.examnotebook.web;

import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Intent;
import android.hardware.biometrics.BiometricManager;
import android.hardware.biometrics.BiometricPrompt;
import android.os.Build;
import android.os.CancellationSignal;

/**
 * Fail-closed system lockscreen authentication without GMS or external dependencies.
 * Requires KeyguardManager.isDeviceSecure() before any prompt or Keystore access.
 */
final class LockAuth {
    interface Callback {
        void onSucceeded();
        void onFailed(String code);
    }

    interface Authenticator {
        boolean isDeviceSecure(Activity activity);
        void authenticate(Activity activity, String title, String subtitle, int requestCode, Callback callback);
        boolean handleActivityResult(int requestCode, int resultCode);
        void cancel();
    }

    static final class DeviceAuthenticator implements Authenticator {
        private CancellationSignal cancellation;
        private int pendingRequest = -1;
        private Callback pendingCallback;

        @Override public boolean isDeviceSecure(Activity activity) {
            if (activity == null) return false;
            KeyguardManager km = activity.getSystemService(KeyguardManager.class);
            return km != null && km.isDeviceSecure();
        }

        @Override
        public void authenticate(Activity activity, String title, String subtitle,
                                 int requestCode, Callback callback) {
            cancel();
            if (!isDeviceSecure(activity)) {
                callback.onFailed("DEVICE_NOT_SECURE");
                return;
            }
            if (Build.VERSION.SDK_INT >= 29) {
                try {
                    CancellationSignal signal = new CancellationSignal();
                    cancellation = signal;
                    BiometricPrompt.Builder builder = new BiometricPrompt.Builder(activity)
                            .setTitle(title)
                            .setSubtitle(subtitle);
                    if (Build.VERSION.SDK_INT >= 30) {
                        builder.setAllowedAuthenticators(
                                BiometricManager.Authenticators.BIOMETRIC_STRONG
                                        | BiometricManager.Authenticators.DEVICE_CREDENTIAL);
                    } else {
                        builder.setDeviceCredentialAllowed(true);
                    }
                    builder.build().authenticate(signal, activity.getMainExecutor(),
                            new BiometricPrompt.AuthenticationCallback() {
                                @Override
                                public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                                    if (cancellation == signal) cancellation = null;
                                    callback.onSucceeded();
                                }

                                @Override
                                public void onAuthenticationError(int errorCode, CharSequence errString) {
                                    if (cancellation == signal) cancellation = null;
                                    if (Build.VERSION.SDK_INT == 29
                                            && (errorCode == BiometricPrompt.BIOMETRIC_ERROR_NO_BIOMETRICS
                                            || errorCode == BiometricPrompt.BIOMETRIC_ERROR_HW_NOT_PRESENT)
                                            && isDeviceSecure(activity)) {
                                        launchConfirmCredential(activity, title, subtitle, requestCode, callback);
                                        return;
                                    }
                                    callback.onFailed(errorCode == BiometricPrompt.BIOMETRIC_ERROR_USER_CANCELED
                                            || errorCode == BiometricPrompt.BIOMETRIC_ERROR_CANCELED
                                            ? "USER_CANCELED" : "AUTH_FAILED");
                                }
                            });
                    return;
                } catch (RuntimeException error) {
                    cancellation = null;
                    if (!isDeviceSecure(activity)) {
                        callback.onFailed("DEVICE_NOT_SECURE");
                        return;
                    }
                    if (Build.VERSION.SDK_INT == 29) {
                        launchConfirmCredential(activity, title, subtitle, requestCode, callback);
                        return;
                    }
                    callback.onFailed("AUTH_FAILED");
                    return;
                }
            }
            launchConfirmCredential(activity, title, subtitle, requestCode, callback);
        }

        @SuppressWarnings("deprecation")
        private void launchConfirmCredential(Activity activity, String title, String subtitle,
                                             int requestCode, Callback callback) {
            if (!isDeviceSecure(activity)) {
                callback.onFailed("DEVICE_NOT_SECURE");
                return;
            }
            KeyguardManager km = activity.getSystemService(KeyguardManager.class);
            Intent intent = km == null ? null : km.createConfirmDeviceCredentialIntent(title, subtitle);
            if (intent == null) {
                callback.onFailed("DEVICE_NOT_SECURE");
                return;
            }
            pendingRequest = requestCode;
            pendingCallback = callback;
            try {
                activity.startActivityForResult(intent, requestCode);
            } catch (RuntimeException error) {
                pendingRequest = -1;
                pendingCallback = null;
                callback.onFailed("AUTH_FAILED");
            }
        }

        @Override public boolean handleActivityResult(int requestCode, int resultCode) {
            if (pendingCallback == null || requestCode != pendingRequest) return false;
            Callback cb = pendingCallback;
            pendingRequest = -1;
            pendingCallback = null;
            if (resultCode == Activity.RESULT_OK) cb.onSucceeded();
            else cb.onFailed("USER_CANCELED");
            return true;
        }

        @Override public void cancel() {
            if (cancellation != null) {
                cancellation.cancel();
                cancellation = null;
            }
            pendingRequest = -1;
            pendingCallback = null;
        }
    }
}
