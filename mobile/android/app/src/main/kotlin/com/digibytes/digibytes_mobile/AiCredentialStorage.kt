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

/** Ollama credentials and cloud disclosure state stay in Android-private storage. */
class AiCredentialStorage(context: Context) {
    private val preferences = context.getSharedPreferences("digibytes-ai-vault", Context.MODE_PRIVATE)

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

    fun hasKey(): Boolean = preferences.contains("secret")

    fun saveKey(value: String) {
        require(value.length <= 4096 && !value.contains('\n') && !value.contains('\r')) { "Invalid Ollama API key." }
        if (value.isBlank()) {
            check(preferences.edit().remove("iv").remove("secret").commit()) { "Could not remove the AI API key." }
            return
        }
        val secret = value.trim()
        require(secret.length >= 8 && secret.all { it.code in 33..126 }) { "Enter a valid Ollama API key." }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, secretKey())
        val ciphertext = cipher.doFinal(secret.toByteArray(Charsets.UTF_8))
        check(preferences.edit()
            .putString("iv", Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .putString("secret", Base64.encodeToString(ciphertext, Base64.NO_WRAP))
            .commit()) { "Could not save the AI API key." }
    }

    fun readKey(): String? {
        val ciphertext = preferences.getString("secret", null) ?: return null
        val iv = preferences.getString("iv", null) ?: error("Reconnect your Ollama API key.")
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, secretKey(), GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)))
        return cipher.doFinal(Base64.decode(ciphertext, Base64.NO_WRAP)).toString(Charsets.UTF_8)
    }

    fun hasCloudConsent(): Boolean = preferences.getBoolean("cloud-consent", false)

    fun saveCloudConsent(value: Boolean) {
        check(preferences.edit().putBoolean("cloud-consent", value).commit()) { "Could not save the AI privacy setting." }
    }

    companion object {
        private const val KEY_ALIAS = "digibytes-ollama-cloud"
    }
}
