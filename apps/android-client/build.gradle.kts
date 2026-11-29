plugins { id("com.android.application"); id("org.jetbrains.kotlin.android") }

android {
    namespace = "io.github.xaque8787.kausway.companion"
    compileSdk = 35
    defaultConfig {
        applicationId = "io.github.xaque8787.kausway.client"
        minSdk = 24
        targetSdk = 35
        versionCode = 1 // Development milestone; release version-code/signing policy follows acceptance.
        versionName = project.version.toString() + "-dev"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        ndk { abiFilters += listOf("arm64-v8a", "armeabi-v7a", "x86_64") }
    }
    buildTypes {
        debug { applicationIdSuffix = ".debug" }
    }
    compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    // A separate consumer of the packaged AAR, just like a third-party application.
    implementation(files("../../dist/kausway-client-android-${project.version}.aar"))
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    androidTestImplementation("androidx.test:runner:1.6.2")
    androidTestImplementation("androidx.test.ext:junit:1.2.1")
    androidTestImplementation("androidx.test.uiautomator:uiautomator:2.3.0")
}
