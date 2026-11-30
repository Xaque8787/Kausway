import java.util.Properties

plugins { id("com.android.application"); id("org.jetbrains.kotlin.android") }

val releaseProperties = Properties().apply {
    file("release-version.properties").inputStream().use { load(it) }
}
val companionVersionCode = releaseProperties.getProperty("versionCode")?.toIntOrNull()
    ?.takeIf { it > 0 } ?: error("Missing synchronized Android versionCode")
val companionAssets = layout.buildDirectory.dir("generated/companion-assets")
val stageNotices = tasks.register<Sync>("stageCompanionNotices") {
    into(companionAssets.map { it.dir("kausway") })
    from("../../LICENSE-MIT", "../../LICENSE-APACHE", "NOTICE")
    from("../../dist/kausway-client-android-${project.version}-notices.tar.gz") {
        rename { "THIRD-PARTY-NOTICES.tgz" }
    }
}

android {
    namespace = "io.github.xaque8787.kausway.companion"
    compileSdk = 35
    defaultConfig {
        applicationId = "io.github.xaque8787.kausway.client"
        minSdk = 24
        targetSdk = 35
        versionCode = companionVersionCode
        versionName = project.version.toString()
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        ndk { abiFilters += listOf("arm64-v8a", "armeabi-v7a", "x86_64") }
    }
    buildTypes {
        debug { applicationIdSuffix = ".debug"; versionNameSuffix = "-dev" }
        release { isMinifyEnabled = false } // Unsigned CI candidate; manual publisher signs these bytes.
    }
    sourceSets.getByName("main").assets.srcDir(companionAssets)
    // Preserve the exact native bytes from the independently verified AAR.
    packaging { jniLibs.keepDebugSymbols += "**/*.so" }
    compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
    kotlinOptions { jvmTarget = "17" }
}

tasks.named("preBuild") { dependsOn(stageNotices) }

dependencies {
    // A separate consumer of the packaged AAR, just like a third-party application.
    implementation(files("../../dist/kausway-client-android-${project.version}.aar"))
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    androidTestImplementation("androidx.test:runner:1.6.2")
    androidTestImplementation("androidx.test.ext:junit:1.2.1")
    androidTestImplementation("androidx.test.uiautomator:uiautomator:2.3.0")
}
