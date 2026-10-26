package com.digibytes.digibytes_mobile

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** HTTPS VPS address and device bearer token; the token is encrypted with Android Keystore. */
class VpsCredentialStorage(context: Context) {
    private val preferences = context.getSharedPreferences("digibytes-vps-vault", Context.MODE_PRIVATE)

    fun endpoint(): String {
        val saved = preferences.getString("endpoint", null)
        if (saved != DEFAULT_ENDPOINT) {
            // Migrate older installs which saved the hostname without port 8443.
            clearToken()
            saveConsent(false)
            check(preferences.edit().putString("endpoint", DEFAULT_ENDPOINT).commit()) {
                "Could not configure the DigiBytes VPS address."
            }
        }
        return DEFAULT_ENDPOINT
    }

    fun hasToken(): Boolean = preferences.contains("token")

    fun hasConsent(): Boolean = preferences.getBoolean("data_consent", false)

    fun saveConsent(value: Boolean) {
        check(preferences.edit().putBoolean("data_consent", value).commit()) { "Could not save VPS data consent." }
    }

    fun saveToken(value: String) {
        require(value.length in 32..128 && value.all { it.code in 33..126 }) { "The VPS returned an invalid device token." }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, secretKey())
        val encrypted = cipher.doFinal(value.toByteArray(Charsets.UTF_8))
        check(preferences.edit()
            .putString("token_iv", Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .putString("token", Base64.encodeToString(encrypted, Base64.NO_WRAP)).commit()) {
            "Could not securely save the VPS device token."
        }
    }

    fun readToken(): String? {
        val encrypted = preferences.getString("token", null) ?: return null
        val iv = preferences.getString("token_iv", null) ?: error("Pair this device again.")
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, secretKey(), GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)))
        return cipher.doFinal(Base64.decode(encrypted, Base64.NO_WRAP)).toString(Charsets.UTF_8)
    }

    fun clearToken() {
        check(preferences.edit().remove("token").remove("token_iv").commit()) { "Could not remove the VPS token." }
    }

    fun clearAll() {
        check(preferences.edit().clear().commit()) { "Could not clear VPS connection data." }
    }

    private fun secretKey(): SecretKey {
        val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (keyStore.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder(KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build())
        }.generateKey()
    }

    companion object {
        private const val KEY_ALIAS = "digibytes-vps-device"
        private const val DEFAULT_ENDPOINT = "https://ai.digibytes.ink:8443"
    }
}
