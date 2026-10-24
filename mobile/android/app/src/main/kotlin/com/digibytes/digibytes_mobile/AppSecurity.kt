package com.digibytes.digibytes_mobile

import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.os.PersistableBundle
import android.view.WindowManager
import java.io.File

/** Local privacy controls; these do not make a compromised device trustworthy. */
object AppSecurity {
    fun protectWindow(activity: Activity) {
        if (!BuildConfig.DEBUG) {
            activity.window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        }
    }

    fun copySensitive(context: Context, text: String) {
        require(text.toByteArray(Charsets.UTF_8).size <= 4 * 1024 * 1024)
        val clip = ClipData.newPlainText("DigiBytes private delivery", text)
        clip.description.extras = PersistableBundle().apply {
            putBoolean("android.content.extra.IS_SENSITIVE", true)
        }
        (context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(clip)
    }

    fun exportFile(root: File, path: String): File {
        val file = File(path).canonicalFile
        val directory = File(root, "exports").canonicalFile
        require(directory.parentFile == root.canonicalFile && file.parentFile == directory && file.isFile) { "Invalid export file." }
        return file
    }

    fun removeStaleTemporaryFiles(root: File, now: Long = System.currentTimeMillis()) {
        // Never touch the database, recovery backups, or purchase journal.
        for (name in listOf("imports", "exports")) {
            val directory = File(root, name).canonicalFile
            if (directory.parentFile != root.canonicalFile) continue
            directory.listFiles()?.forEach { candidate ->
                val file = candidate.canonicalFile
                if (file.parentFile == directory && file.isFile && now - file.lastModified() > 24L * 60 * 60 * 1000) {
                    file.delete()
                }
            }
        }
    }
}
