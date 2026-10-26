package com.digibytes.digibytes_mobile

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.system.Os
import android.system.OsConstants
import android.util.AtomicFile
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.math.BigDecimal
import java.security.KeyStore
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Owner-only credentials stay in Android Keystore, separate from SQL exports. */
class QuickDigiStorage(private val context: Context, private val root: File) {
    private val preferences = context.getSharedPreferences("quickdigi-vault", Context.MODE_PRIVATE)
    private val journal get() = AtomicFile(File(root, "quickdigi-orders.json"))

    private fun secretKey(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey("digibytes-quickdigi", null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder("digibytes-quickdigi", KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        }.generateKey()
    }

    fun saveKey(value: String) {
        require(value.length <= 4096 && !value.contains('\n') && !value.contains('\r')) { "Invalid API key." }
        if (value.isBlank()) {
            check(preferences.edit().clear().commit()) { "Could not disconnect QuickDigi." }
            return
        }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, secretKey())
        val encrypted = cipher.doFinal(value.trim().toByteArray(Charsets.UTF_8))
        check(preferences.edit()
            .putString("iv", Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .putString("secret", Base64.encodeToString(encrypted, Base64.NO_WRAP)).commit()) { "Could not save API key." }
    }

    fun readKey(): String? {
        val encrypted = preferences.getString("secret", null) ?: return null
        val iv = preferences.getString("iv", null) ?: error("Reconnect your QuickDigi API key.")
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, secretKey(), GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)))
        return cipher.doFinal(Base64.decode(encrypted, Base64.NO_WRAP)).toString(Charsets.UTF_8)
    }

    private fun read(): JSONArray {
        // Android 7–9 may leave only AtomicFile's legacy backup after a crash.
        if (!journal.baseFile.exists() && !File(root, "quickdigi-orders.json.bak").exists()) return JSONArray()
        val value = journal.openRead().use { JSONObject(it.readBytes().toString(Charsets.UTF_8)) }
        require(value.getInt("version") == 1) { "Unsupported supplier journal version." }
        return value.getJSONArray("orders")
    }

    private fun write(orders: JSONArray) {
        val value = JSONObject().put("version", 1).put("orders", orders).toString().toByteArray(Charsets.UTF_8)
        require(value.size <= 20 * 1024 * 1024) { "Supplier journal is full. Export it before continuing." }
        val output = journal.startWrite()
        var finished = false
        try {
            output.write(value)
            output.fd.sync() // A failed sync must stop the financial request.
            journal.finishWrite(output)
            finished = true
            val directory = Os.open(root.path, OsConstants.O_RDONLY, 0)
            try { Os.fsync(directory) } finally { Os.close(directory) }
            // AtomicFile can log rename errors instead of throwing. Verify the commit.
            check(journal.openRead().use { it.readBytes() }.contentEquals(value)) { "Supplier journal could not be committed." }
        } catch (error: Exception) {
            if (!finished) journal.failWrite(output)
            throw error
        }
    }

    private fun validateBody(body: String) {
        require(body.toByteArray(Charsets.UTF_8).size <= 16384)
        val value = JSONObject(body)
        require(value.keys().asSequence().toSet() == setOf("product_id", "quantity", "unit_price_usdt", "price_fingerprint", "inputs"))
        require(value.getString("product_id").isNotBlank())
        require(value.get("quantity") is Int && value.getInt("quantity") in 1..100)
        val price = value.getString("unit_price_usdt")
        require(Regex("[0-9]+\\.[0-9]{2}").matches(price))
        require(BigDecimal(price).multiply(BigDecimal(value.getInt("quantity"))) < BigDecimal("15.00"))
        require(Regex("[0-9a-f]{64}").matches(value.getString("price_fingerprint")))
        require(value.getJSONObject("inputs").length() == 0)
    }

    fun loadOrders(): String = read().toString()

    fun prepare(body: String, receipt: String, retail: String): String {
        validateBody(body)
        require(receipt.isNotBlank() && receipt.length <= 240) { "Enter the verified customer payment reference." }
        require(Regex("[0-9]+\\.[0-9]{2}").matches(retail)) { "Invalid selling price." }
        require(BigDecimal(retail) >= BigDecimal(JSONObject(body).getString("unit_price_usdt")))
        val orders = read()
        for (index in 0 until orders.length()) {
            val existing = orders.getJSONObject(index)
            if (existing.getString("receipt") == receipt.trim()) {
                require(existing.getString("request_body") == body && existing.getString("retail_unit_price") == retail) {
                    "This payment reference already belongs to a different saved purchase. Open saved orders."
                }
                return existing.toString()
            }
        }
        val identity = "digibytes-order-${UUID.randomUUID()}"
        val record = JSONObject().put("local_id", identity).put("identity", identity)
            .put("request_body", body).put("receipt", receipt.trim()).put("retail_unit_price", retail)
            .put("created_at", SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US).apply { timeZone = TimeZone.getTimeZone("UTC") }.format(Date())).put("state", "prepared")
            .put("supplier_id", "").put("status", "").put("delivery_ready", false)
        orders.put(record)
        write(orders) // Commit identity and exact original body before any HTTPS purchase call.
        return record.toString()
    }

    fun update(id: String, patch: JSONObject) {
        val allowed = setOf("state", "supplier_id", "status", "commerce_status", "fulfillment_status", "delivery_ready", "last_error")
        require(patch.keys().asSequence().all { it in allowed })
        val orders = read()
        for (index in 0 until orders.length()) {
            val existing = orders.getJSONObject(index)
            if (existing.getString("local_id") != id) continue
            if (patch.has("supplier_id") && existing.optString("supplier_id").isNotEmpty()) {
                require(patch.getString("supplier_id") == existing.getString("supplier_id")) { "Supplier order identity changed." }
            }
            patch.keys().forEach { key -> existing.put(key, patch.get(key)) }
            write(orders)
            return
        }
        error("Saved supplier order was not found.")
    }

    fun export(): String {
        val directory = File(root, "exports").apply { mkdirs() }
        val file = File(directory, "quickdigi-orders-${System.currentTimeMillis()}.json")
        file.writeText(JSONObject().put("version", 1).put("orders", read()).toString(2), Charsets.UTF_8)
        return file.absolutePath
    }

    fun importJournal(file: File): Int {
        require(file.length() <= 20L * 1024 * 1024) { "Supplier journal is too large." }
        val value = JSONObject(file.readText(Charsets.UTF_8))
        require(value.getInt("version") == 1)
        val incoming = value.getJSONArray("orders")
        val existing = read()
        val byIdentity = mutableMapOf<String, JSONObject>()
        val byReceipt = mutableMapOf<String, JSONObject>()
        for (index in 0 until existing.length()) {
            val record = existing.getJSONObject(index)
            byIdentity[record.getString("identity")] = record
            byReceipt[record.getString("receipt")] = record
        }
        var added = 0
        for (index in 0 until incoming.length()) {
            val record = incoming.getJSONObject(index)
            val identity = record.getString("identity")
            require(Regex("[A-Za-z0-9_.:-]{8,128}").matches(identity) && record.getString("local_id") == identity)
            validateBody(record.getString("request_body"))
            val receipt = record.getString("receipt")
            require(receipt.isNotBlank() && receipt == receipt.trim() && receipt.length <= 240)
            val retail = record.getString("retail_unit_price")
            require(retail.length <= 13 && Regex("[0-9]+\\.[0-9]{2}").matches(retail))
            require(BigDecimal(retail) <= BigDecimal("1000000000.00") && BigDecimal(retail) >= BigDecimal(JSONObject(record.getString("request_body")).getString("unit_price_usdt")))
            val previous = byIdentity[identity] ?: byReceipt[receipt]
            if (previous != null) {
                require(previous.getString("identity") == identity && previous.getString("request_body") == record.getString("request_body") &&
                    previous.getString("receipt") == receipt && previous.getString("retail_unit_price") == record.getString("retail_unit_price")) {
                    "Conflicting supplier order journal. Nothing was imported."
                }
                continue // Keep current local state; an old export never overwrites it.
            }
            require(record.keys().asSequence().all { it in setOf("local_id", "identity", "request_body", "receipt", "retail_unit_price",
                "created_at", "state", "supplier_id", "status", "commerce_status", "fulfillment_status", "delivery_ready", "last_error") })
            existing.put(record)
            byIdentity[identity] = record
            byReceipt[receipt] = record
            added++
        }
        write(existing)
        return added
    }
}
