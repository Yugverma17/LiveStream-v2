// Agrocast Remote: the MK15 app. Kotlin for the screen and the background service; the
// gimbal work is the same Python agent as rc/gimbal_agent, run inside the app (Chaquopy).
import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

// Signing key lives OUTSIDE the repository (see build-app.ps1). Back it up: Android only
// accepts an app update signed with the same key.
val signing = Properties().apply {
    val f = file(System.getenv("AGROCAST_SIGNING") ?: "../../../../keys/agrocast-remote.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

android {
    namespace = "com.agrocast.remote"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.agrocast.remote"
        minSdk = 24
        targetSdk = 34
        versionCode = 1
        versionName = "1.0"
        ndk { abiFilters += listOf("arm64-v8a", "armeabi-v7a") }
    }

    signingConfigs {
        create("release") {
            if (signing.isNotEmpty()) {
                storeFile = file(signing.getProperty("storeFile"))
                storePassword = signing.getProperty("storePassword")
                keyAlias = signing.getProperty("keyAlias")
                keyPassword = signing.getProperty("keyPassword")
            }
        }
    }
    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("release")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

// The tested gimbal agent (rc/gimbal_agent) is copied in at build time, so there is one copy
// of that code. Newer versions then arrive from livestreamxk.com by themselves.
val copyAgent by tasks.registering(Sync::class) {
    from("../../gimbal_agent") { exclude("**/__pycache__/**", "**/*.pyc") }
    into(layout.buildDirectory.dir("agent-python/gimbal_agent"))
}
tasks.named("preBuild") { dependsOn(copyAgent) }
tasks.matching { it.name.startsWith("merge") && it.name.endsWith("PythonSources") }
    .configureEach { dependsOn(copyAgent) }

chaquopy {
    defaultConfig {
        version = "3.10"          // 3.10 runs on 32- and 64-bit Android (3.12 is 64-bit only)
        System.getenv("AGROCAST_BUILD_PYTHON")?.let { buildPython(it) }
        pip { install("requests") }
    }
    sourceSets {
        getByName("main") {
            srcDir("src/main/python")
            srcDir(layout.buildDirectory.dir("agent-python"))
        }
    }
}
