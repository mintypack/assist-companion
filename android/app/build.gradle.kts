plugins {
    alias(libs.plugins.android.application)
}

// The release workflow passes the version from the git tag and the signing key from repo secrets
val appVersionName = providers.gradleProperty("appVersionName").getOrElse("0.1.0")
val appVersionCode = providers.gradleProperty("appVersionCode").map(String::toInt).getOrElse(1)
val releaseKeystore = providers.environmentVariable("RELEASE_KEYSTORE").orNull

android {
    namespace = "io.github.mintypack.companion"
    compileSdk = 37

    defaultConfig {
        applicationId = "io.github.mintypack.companion"
        minSdk = 34
        targetSdk = 37
        versionCode = appVersionCode
        versionName = appVersionName

        // Package native libraries for 64-bit ARM only, the CPU of current tablets and phones
        ndk {
            abiFilters += "arm64-v8a"
        }
    }

    signingConfigs {
        if (releaseKeystore != null) {
            create("release") {
                storeFile = file(releaseKeystore)
                storePassword = providers.environmentVariable("RELEASE_KEYSTORE_PASSWORD").get()
                keyAlias = providers.environmentVariable("RELEASE_KEY_ALIAS").get()
                keyPassword = providers.environmentVariable("RELEASE_KEY_PASSWORD").get()
            }
        }
    }

    buildTypes {
        release {
            // Without a key (a local build) the release APK is unsigned
            signingConfig = signingConfigs.findByName("release")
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
    // CameraX takes the look photos; the stage owns a small LifecycleOwner for it
    implementation(libs.camera.core)
    implementation(libs.camera.camera2)
    implementation(libs.camera.lifecycle)
    implementation(libs.camera.view)
    implementation(libs.lifecycle.runtime)
    testImplementation(libs.junit)
    testImplementation(libs.mockwebserver)
    // The Android SDK org.json is a stub in JVM unit tests
    testImplementation(libs.org.json)
}
