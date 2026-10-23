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
            // Without a release key, Gradle produces an unsigned build.
            signingConfig = if (keystorePath != null) signingConfigs.getByName("release") else null
        }
    }
}

chaquopy { defaultConfig { version = "3.13" } }
flutter { source = "../.." }
dependencies { implementation("com.google.android.gms:play-services-auth:21.5.0") }
