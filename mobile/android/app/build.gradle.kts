plugins {
    id("com.android.application")
    id("kotlin-android")
    id("dev.flutter.flutter-gradle-plugin")
    id("com.chaquo.python")
}

android {
    namespace = "com.digibytes.digibytes_mobile"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = JavaVersion.VERSION_17.toString() }
    buildFeatures { buildConfig = true }
    defaultConfig {
        applicationId = "com.digibytes.digibytes_mobile"
        minSdk = 24
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }
    val keystorePath = System.getenv("DIGIBYTES_KEYSTORE")
    signingConfigs {
        if (keystorePath != null) {
            create("release") {
                storeFile = file(keystorePath)
                storePassword = System.getenv("DIGIBYTES_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("DIGIBYTES_KEY_ALIAS")
                keyPassword = System.getenv("DIGIBYTES_KEY_PASSWORD")
            }
        }
    }
    buildTypes {
        release {
            signingConfig = if (keystorePath != null) signingConfigs.getByName("release") else null
            isDebuggable = false
            isJniDebuggable = false
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        System.getenv("DIGIBYTES_BUILD_PYTHON")?.let { buildPython(it) }
        // Fail compilation rather than silently shipping readable Python source.
        pyc { src = true; pip = true; stdlib = true }
    }
}

val validateReleaseSecurity by tasks.registering {
    doLast {
        val required = listOf("DIGIBYTES_KEYSTORE", "DIGIBYTES_KEYSTORE_PASSWORD", "DIGIBYTES_KEY_ALIAS", "DIGIBYTES_KEY_PASSWORD")
        check(required.all { !System.getenv(it).isNullOrBlank() }) {
            "Release signing is required. Set the four DIGIBYTES_KEYSTORE / KEY environment variables documented in mobile/README.md."
        }
        check(file(System.getenv("DIGIBYTES_KEYSTORE")).isFile) { "Release keystore file not found." }
        check(project.findProperty("dart-obfuscation")?.toString() == "true" &&
              !project.findProperty("split-debug-info")?.toString().isNullOrBlank()) {
            "Release builds require --obfuscate and --split-debug-info. Use scripts/build-android-release.py."
        }
    }
}
tasks.matching { it.name == "preReleaseBuild" }.configureEach { dependsOn(validateReleaseSecurity) }
flutter { source = "../.." }
dependencies {
    implementation("com.google.android.gms:play-services-auth:21.5.0")
    testImplementation("junit:junit:4.13.2")
}
