package com.digibytes.digibytes_mobile

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.google.android.gms.auth.api.identity.AuthorizationRequest
import com.google.android.gms.auth.api.identity.Identity
import com.google.android.gms.common.api.Scope
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.ByteArrayOutputStream
import java.net.URL
import java.util.UUID
import java.util.concurrent.Executor
import java.util.concurrent.Executors
import javax.net.ssl.HttpsURLConnection

class MainActivity : FlutterActivity() {
    private val worker = Executors.newSingleThreadExecutor()
    private val vpsWorker = Executors.newSingleThreadExecutor()
    private val root by lazy { File(filesDir, "digibytes").apply { mkdirs() } }
    private val quickDigi by lazy { QuickDigiStorage(applicationContext, root) }
    private val aiCredentials by lazy { AiCredentialStorage(applicationContext) }
    private val vpsCredentials by lazy { VpsCredentialStorage(applicationContext) }
    private val exchangeCredentials by lazy { ExchangeCredentialStorage(applicationContext) }
    private var pending: MethodChannel.Result? = null
    private var exportFile: File? = null
    private var importExtension = ""
    private val authorization by lazy { Identity.getAuthorizationClient(this) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        worker.execute { runCatching { AppSecurity.removeStaleTemporaryFiles(root) } }
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "digibytes/native")
            .setMethodCallHandler { call, result ->
                try { handle(call, result) }
                catch (e: Exception) {
                    if (pending === result) pending = null
                    result.error("native", e.localizedMessage, null)
                }
            }
    }

    private fun inBackground(result: MethodChannel.Result, executor: Executor = worker, work: () -> Any?) {
        executor.execute {
            try {
                val value = work()
                runOnUiThread { result.success(value) }
            } catch (e: Exception) {
                runOnUiThread { result.error("native", e.localizedMessage, null) }
            }
        }
    }

    private fun vpsHttp(endpoint: String, path: String, method: String, body: String?, token: String?): String {
        val connection = (URL(endpoint + path).openConnection() as HttpsURLConnection).apply {
            requestMethod = method
            connectTimeout = 10_000
            readTimeout = 130_000
            instanceFollowRedirects = false
            setRequestProperty("Accept", "application/json")
            setRequestProperty("Cache-Control", "no-store")
            if (token != null) setRequestProperty("Authorization", "Bearer $token")
            if (body != null) {
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
            }
        }
        try {
            if (body != null) connection.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
            val status = connection.responseCode
            val stream = if (status in 200..299) connection.inputStream else connection.errorStream
            val bytes = stream?.use { input ->
                val output = ByteArrayOutputStream()
                val buffer = ByteArray(8192)
                var total = 0
                while (true) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    total += count
                    require(total <= 2_000_000) { "VPS response is too large." }
                    output.write(buffer, 0, count)
                }
                output.toByteArray()
            } ?: ByteArray(0)
            val response = bytes.toString(Charsets.UTF_8)
            if (status !in 200..299) {
                val message = runCatching { JSONObject(response).optString("error") }.getOrNull()
                error(message?.takeIf { it.isNotBlank() } ?: "VPS request failed with HTTP $status.")
            }
            return response
        } finally {
            connection.disconnect()
        }
    }

    private fun ownFile(path: String): File {
        val file = File(path).canonicalFile
        require(file.path.startsWith(root.canonicalPath + File.separator)) { "Invalid app file." }
        return file
    }

    private fun pythonDispatch(request: String, aiApiKey: String? = null, exchangeCredentialsJson: String? = null): String {
        if (!Python.isStarted()) Python.start(AndroidPlatform(applicationContext))
        val module = Python.getInstance().getModule("digibytes.mobile_bridge")
        return when {
            exchangeCredentialsJson != null -> module.callAttr("dispatch", root.absolutePath, request, "", exchangeCredentialsJson).toString()
            aiApiKey != null -> module.callAttr("dispatch", root.absolutePath, request, aiApiKey).toString()
            else -> module.callAttr("dispatch", root.absolutePath, request).toString()
        }
    }

    private fun interactive(result: MethodChannel.Result) {
        check(pending == null) { "Finish the current file picker or sign-in first." }
        pending = result
    }

    private fun handle(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "getNavigationState" -> {
                val preferences = getSharedPreferences("digibytes-navigation", MODE_PRIVATE)
                val historyJson = runCatching {
                    JSONArray(preferences.getString("history", "[]") ?: "[]")
                }.getOrDefault(JSONArray())
                val history = mutableListOf<Int>()
                for (index in 0 until historyJson.length()) {
                    val page = historyJson.optInt(index, -1)
                    if (page in 0..7) history.add(page)
                }
                result.success(
                    mapOf(
                        "page" to preferences.getInt("page", 0),
                        "history" to history,
                        "searches" to preferences.getString("searches", "{}"),
                        "scrolls" to preferences.getString("scrolls", "{}"),
                    ),
                )
            }
            "saveNavigationState" -> {
                val page = call.argument<Int>("page") ?: 0
                require(page in 0..7) { "Invalid navigation page." }
                val history = call.argument<List<*>>("history") ?: emptyList<Any>()
                val historyJson = JSONArray()
                history.forEach { value ->
                    val previousPage = (value as? Number)?.toInt()
                    if (previousPage != null && previousPage in 0..7) {
                        historyJson.put(previousPage)
                    }
                }
                val searches = call.argument<String>("searches") ?: "{}"
                val scrolls = call.argument<String>("scrolls") ?: "{}"
                JSONObject(searches)
                JSONObject(scrolls)
                getSharedPreferences("digibytes-navigation", MODE_PRIVATE)
                    .edit()
                    .putInt("page", page)
                    .putString("history", historyJson.toString())
                    .putString("searches", searches)
                    .putString("scrolls", scrolls)
                    .commit()
                result.success(null)
            }
            "copySensitiveText" -> {
                AppSecurity.copySensitive(this, call.argument<String>("text")!!)
                result.success(null)
            }
            "quickdigiGetKey" -> inBackground(result) { quickDigi.readKey() }
            "quickdigiSetKey" -> {
                val key = call.argument<String>("key")!!
                inBackground(result) { quickDigi.saveKey(key); null }
            }
            "aiHasKey" -> result.success(aiCredentials.hasKey())
            "aiHasCloudConsent" -> result.success(aiCredentials.hasCloudConsent())
            "vpsConfig" -> result.success(mapOf(
                "endpoint" to vpsCredentials.endpoint(),
                "hasToken" to vpsCredentials.hasToken(),
                "hasConsent" to vpsCredentials.hasConsent(),
            ))
            "vpsSaveConsent" -> {
                vpsCredentials.saveConsent(call.argument<Boolean>("consent") == true)
                result.success(null)
            }
            "vpsStartPair" -> inBackground(result, vpsWorker) {
                val endpoint = vpsCredentials.endpoint()
                val response = JSONObject(vpsHttp(endpoint, "/v1/pair/start", "POST",
                    JSONObject().put("device_name", "Android DigiBytes").toString(), null))
                vpsCredentials.saveToken(response.getString("token"))
                response.remove("token")
                response.toString()
            }
            "vpsCheckStatus" -> inBackground(result, vpsWorker) {
                val endpoint = vpsCredentials.endpoint()
                val token = vpsCredentials.readToken() ?: error("Start Android pairing first.")
                vpsHttp(endpoint, "/v1/device/status", "GET", null, token)
            }
            "vpsRequest" -> inBackground(result, vpsWorker) {
                val path = call.argument<String>("path") ?: error("Missing VPS request path.")
                require(path in setOf("/v1/ai/ask", "/v1/ai/decide")) { "Unsupported VPS request." }
                val endpoint = vpsCredentials.endpoint()
                val token = vpsCredentials.readToken() ?: error("Pair this device with Telegram first.")
                vpsHttp(endpoint, path, "POST", call.argument<String>("body") ?: "{}", token)
            }
            "vpsDisconnect" -> inBackground(result, vpsWorker) {
                val endpoint = vpsCredentials.endpoint()
                val token = vpsCredentials.readToken()
                if (token != null) {
                    vpsHttp(endpoint, "/v1/device/revoke", "POST", "{}", token)
                }
                vpsCredentials.clearAll()
                null
            }
            "aiSaveCloudConsent" -> {
                val consent = call.argument<Boolean>("consent") ?: false
                inBackground(result) { aiCredentials.saveCloudConsent(consent); null }
            }
            "aiSetKey" -> {
                val key = call.argument<String>("key") ?: ""
                inBackground(result) {
                    aiCredentials.saveKey(key)
                    pythonDispatch("{\"action\":\"ai_reset\",\"data\":{}}")
                    null
                }
            }
            "aiClearKey" -> inBackground(result) {
                aiCredentials.saveKey("")
                aiCredentials.saveCloudConsent(false)
                pythonDispatch("{\"action\":\"ai_reset\",\"data\":{}}")
                null
            }
            "aiAsk" -> {
                val request = call.arguments as String
                inBackground(result) {
                    val key = aiCredentials.readKey() ?: error("Add your Ollama API key in Android Copilot settings.")
                    pythonDispatch(request, key)
                }
            }
            "exchangeHasCredentials" -> result.success(exchangeCredentials.has(call.argument<String>("exchange")!!))
            "exchangeSaveCredentials" -> {
                val exchange = call.argument<String>("exchange")!!
                val key = call.argument<String>("key")!!
                val secret = call.argument<String>("secret")!!
                inBackground(result) { exchangeCredentials.save(exchange, key, secret); null }
            }
            "exchangeDeleteCredentials" -> {
                val exchange = call.argument<String>("exchange")!!
                inBackground(result) { exchangeCredentials.delete(exchange); null }
            }
            "quickdigiLoadOrders" -> inBackground(result) { quickDigi.loadOrders() }
            "quickdigiPrepare" -> {
                val body = call.argument<String>("body")!!
                val receipt = call.argument<String>("receipt")!!
                val retail = call.argument<String>("retail")!!
                inBackground(result) { quickDigi.prepare(body, receipt, retail) }
            }
            "quickdigiUpdateOrder" -> {
                val id = call.argument<String>("id")!!
                val patch = JSONObject(call.argument<String>("patch")!!)
                inBackground(result) { quickDigi.update(id, patch); null }
            }
            "quickdigiExportDelivery" -> {
                val content = call.argument<String>("content")!!
                require(content.toByteArray(Charsets.UTF_8).size <= 4 * 1024 * 1024)
                inBackground(result) {
                    val directory = File(root, "exports").apply { mkdirs() }
                    val file = File(directory, "delivery-${UUID.randomUUID()}.txt")
                    file.writeBytes(content.toByteArray(Charsets.UTF_8))
                    file.absolutePath
                }
            }
            "quickdigiExportJournal" -> inBackground(result) { quickDigi.export() }
            "quickdigiImportJournal" -> {
                val file = ownFile(call.argument<String>("path")!!)
                inBackground(result) { quickDigi.importJournal(file) }
            }
            "backend" -> {
                val request = call.arguments as String
                val payload = JSONObject(request)
                if (payload.optString("action") == "exchange_balance") {
                    val exchange = payload.getJSONObject("data").getString("exchange")
                    inBackground(result) {
                        val credentials = exchangeCredentials.read(exchange) ?: error("Connect a read-only API key first.")
                        pythonDispatch(request, exchangeCredentialsJson = credentials)
                    }
                } else inBackground(result) { pythonDispatch(request) }
            }
            "pickFile" -> {
                val extension = call.argument<String>("extension")!!
                require(extension in listOf("csv", "sql", "json"))
                interactive(result)
                importExtension = extension
                startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    // Providers disagree about SQL/CSV MIME types. Python validates the content.
                    type = "*/*"
                }, PICK)
            }
            "saveFile" -> {
                val file = AppSecurity.exportFile(root, call.argument<String>("path")!!)
                interactive(result)
                exportFile = file
                startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = when (file.extension.lowercase()) {
                        "zip" -> "application/zip"
                        "csv" -> "text/csv"
                        "png" -> "image/png"
                        else -> "text/plain"
                    }
                    putExtra(Intent.EXTRA_TITLE, file.name)
                }, SAVE)
            }
            "authorizeGoogle" -> {
                interactive(result)
                val builder = AuthorizationRequest.builder()
                    .setRequestedScopes(listOf(Scope("https://www.googleapis.com/auth/drive.file")))
                if (call.argument<Boolean>("selectAccount") == true) {
                    builder.setPrompt(AuthorizationRequest.Prompt.SELECT_ACCOUNT)
                }
                authorization.authorize(builder.build())
                    .addOnSuccessListener { auth ->
                        if (auth.hasResolution()) {
                            try {
                                startIntentSenderForResult(auth.pendingIntent!!.intentSender, AUTH, null, 0, 0, 0)
                            } catch (e: Exception) { fail(e) }
                        } else { finishAuthorization(auth.accessToken) }
                    }
                    .addOnFailureListener { fail(it) }
            }
            "openUrl" -> {
                val uri = Uri.parse(call.argument<String>("url")!!)
                require(uri.scheme == "https" && uri.port in listOf(-1, 443) && uri.userInfo == null &&
                    (uri.host == "docs.google.com" ||
                        (uri.host == "ollama.com" && uri.path == "/settings/keys")))
                startActivity(Intent(Intent.ACTION_VIEW, uri))
                result.success(null)
            }
            else -> result.notImplemented()
        }
    }

    private fun fail(error: Exception) {
        val result = pending
        pending = null
        result?.error("authorization", error.localizedMessage ?: "Google sign-in failed.", null)
    }

    private fun finishAuthorization(token: String?) {
        val result = pending
        pending = null
        if (token.isNullOrBlank()) result?.error("authorization", "Google did not grant access.", null)
        else result?.success(token)
    }

    @Deprecated("Flutter's activity result bridge uses this callback")
    override fun onActivityResult(requestCode: Int, resultCode: Int, intent: Intent?) {
        if (requestCode !in listOf(PICK, SAVE, AUTH)) {
            super.onActivityResult(requestCode, resultCode, intent)
            return
        }
        val result = pending ?: return
        if (resultCode != Activity.RESULT_OK) {
            exportFile?.delete()
            exportFile = null
            pending = null
            result.success(null)
            return
        }
        if (requestCode == AUTH) {
            try {
                finishAuthorization(authorization.getAuthorizationResultFromIntent(intent!!).accessToken)
            } catch (e: Exception) { fail(e) }
            return
        }
        pending = null
        val uri = intent?.data
        if (uri == null) {
            exportFile?.delete()
            exportFile = null
            result.error("file", "No file selected.", null)
            return
        }
        val extension = importExtension
        val source = exportFile
        exportFile = null
        inBackground(result) {
            if (requestCode == PICK) {
                val directory = File(root, "imports").apply { mkdirs() }
                val file = File(directory, "${UUID.randomUUID()}.$extension")
                try {
                    contentResolver.openInputStream(uri)!!.use { input ->
                        file.outputStream().use { output ->
                            val buffer = ByteArray(8192)
                            var count = 0L
                            while (true) {
                                val size = input.read(buffer)
                                if (size < 0) break
                                count += size
                                require(count <= 50L * 1024 * 1024) { "The selected file exceeds 50 MB." }
                                output.write(buffer, 0, size)
                            }
                        }
                    }
                    file.absolutePath
                } catch (e: Exception) { file.delete(); throw e }
            } else {
                try {
                    contentResolver.openOutputStream(uri, "wt")!!.use { output ->
                        source!!.inputStream().use { it.copyTo(output) }
                    }
                    true
                } finally {
                    source?.delete()
                }
            }
        }
    }

    override fun onDestroy() {
        worker.shutdown()
        super.onDestroy()
    }

    companion object {
        private const val PICK = 9101
        private const val SAVE = 9102
        private const val AUTH = 9103
    }
}
