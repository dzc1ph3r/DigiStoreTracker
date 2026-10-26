package com.digibytes.digibytes_mobile

import java.io.File
import java.nio.file.Files
import org.junit.Assert.*
import org.junit.Test

class AppSecurityFilesTest {
    @Test fun expiredTemporaryFilesAreRemovedWithoutTouchingLedgerOrOrders() {
        val root = Files.createTempDirectory("digibytes-security").toFile()
        try {
            val now = System.currentTimeMillis()
            val old = now - 25L * 60 * 60 * 1000
            val export = File(root, "exports/delivery.txt").apply { parentFile!!.mkdirs(); writeText("private"); setLastModified(old) }
            val imported = File(root, "imports/data.sql").apply { parentFile!!.mkdirs(); writeText("private"); setLastModified(old) }
            val fresh = File(root, "exports/recent.sql").apply { writeText("recent") }
            val ledger = File(root, "store.sqlite3").apply { writeText("ledger"); setLastModified(old) }
            val orders = File(root, "quickdigi-orders.json").apply { writeText("orders"); setLastModified(old) }
            AppSecurity.removeStaleTemporaryFiles(root, now)
            assertFalse(export.exists())
            assertFalse(imported.exists())
            assertTrue(fresh.exists())
            assertEquals("ledger", ledger.readText())
            assertEquals("orders", orders.readText())
        } finally { root.deleteRecursively() }
    }

    @Test fun onlyGeneratedExportFilesCanBeSaved() {
        val root = Files.createTempDirectory("digibytes-security").toFile()
        try {
            val export = File(root, "exports/delivery.txt").apply { parentFile!!.mkdirs(); writeText("private") }
            val ledger = File(root, "store.sqlite3").apply { writeText("ledger") }
            assertEquals(export.canonicalFile, AppSecurity.exportFile(root, export.path))
            try {
                AppSecurity.exportFile(root, ledger.path)
                fail("Raw ledger export should be rejected")
            } catch (_: IllegalArgumentException) { }
        } finally { root.deleteRecursively() }
    }

    @Test fun exportSymlinkCannotEscapeIntoPrivateAppData() {
        val root = Files.createTempDirectory("digibytes-security").toFile()
        try {
            val ledger = File(root, "store.sqlite3").apply { writeText("ledger") }
            val link = File(root, "exports/escape.sql").apply { parentFile!!.mkdirs() }
            Files.createSymbolicLink(link.toPath(), ledger.toPath())
            try {
                AppSecurity.exportFile(root, link.path)
                fail("Symlink export should be rejected")
            } catch (_: IllegalArgumentException) { }
        } finally { root.deleteRecursively() }
    }
}
