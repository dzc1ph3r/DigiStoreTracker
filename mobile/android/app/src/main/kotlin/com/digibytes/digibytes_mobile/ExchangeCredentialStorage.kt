package com.digibytes.digibytes_mobile

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Binance and Bybit read-only API credentials stay encrypted with an Android Keystore key. */
class ExchangeCredentialStorage(context: Context) {
    private val preferences = context.getSharedPreferences("digibytes-exchange-vault", Context.MODE_PRIVATE)

    private fun secretKey(): SecretKey {
        val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (keyStore.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder(KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build())
        }.generateKey()
    }

    private fun pref(exchange: String, suffix: String): String {
        require(exchange in listOf("binance", "bybit")) { "Unsupported exchange." }
        return "$exchange-$suffix"
    }

    fun has(exchange: String): Boolean = preferences.contains(pref(exchange, "secret"))

    fun save(exchange: String, apiKey: String, apiSecret: String) {
        require(apiKey.length in 16..256 && apiSecret.length in 16..256 &&
            (apiKey + apiSecret).none { it.isWhitespace() }) { "Enter a valid API key and secret." }
        val payload = JSONObject().put("api_key", apiKey.trim()).put("api_secret", apiSecret.trim()).toString()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, secretKey())
        val encrypted = cipher.doFinal(payload.toByteArray(Charsets.UTF_8))
        check(preferences.edit()
            .putString(pref(exchange, "iv"), Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .putString(pref(exchange, "secret"), Base64.encodeToString(encrypted, Base64.NO_WRAP))
            .commit()) { "Could not save the exchange API key securely." }
    }

    fun read(exchange: String): String? {
        val encrypted = preferences.getString(pref(exchange, "secret"), null) ?: return null
        val iv = preferences.getString(pref(exchange, "iv"), null) ?: error("Reconnect the exchange API key.")
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, secretKey(), GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)))
        return cipher.doFinal(Base64.decode(encrypted, Base64.NO_WRAP)).toString(Charsets.UTF_8)
    }

    fun delete(exchange: String) {
        check(preferences.edit().remove(pref(exchange, "iv")).remove(pref(exchange, "secret")).commit()) {
            "Could not remove the exchange API key."
        }
    }

    companion object { private const val KEY_ALIAS = "digibytes-exchange-read-only" }
}
