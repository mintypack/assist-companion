plugins {
    alias(libs.plugins.android.application)
}

android {
    namespace = "io.github.mintypack.companion"
    compileSdk = 37

    defaultConfig {
        applicationId = "io.github.mintypack.companion"
        minSdk = 34
        targetSdk = 37
        versionCode = 1
        versionName = "0.1.0"

        // Package native libraries for 64-bit ARM only, the CPU of current tablets and phones
        ndk {
            abiFilters += "arm64-v8a"
        }
    }

    buildFeatures {
        // BuildConfig.DEBUG turns on the debug-only mic diagnostics
        buildConfig = true
    }

    lint {
        // A tablet-only app; ChromeOS x86 devices are not a target, so the arm64-only build is intended
        disable += "ChromeOsAbiSupport"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    // sherpa-onnx library (Kotlin API and native libraries), placed by scripts/fetch-native.sh
    implementation(files("libs/sherpa-onnx.aar"))
    implementation(libs.okhttp)
    testImplementation(libs.junit)
    testImplementation(libs.mockwebserver)
    // The Android SDK org.json is a stub in JVM unit tests
    testImplementation(libs.org.json)
}
