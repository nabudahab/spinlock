import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Comma-separated ABIs for the Rust bridge, e.g. -PspinlockAbis=arm64-v8a,x86_64 for the emulator.
val abis = (findProperty("spinlockAbis") as String? ?: "arm64-v8a").split(",")
val jniOut = layout.buildDirectory.dir("rust/jniLibs")

android {
    namespace = "app.spinlock"
    compileSdk = 35

    defaultConfig {
        applicationId = "app.spinlock"
        minSdk = 26  // keep in step with api in build-native.sh
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
            // Sideloadable for now. Swap in a real key before any store upload.
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    sourceSets["main"].apply {
        assets.srcDir(rootProject.file("../spinlock/data"))  // the same course tables as the desktop app
        jniLibs.srcDir(jniOut)
    }

    dependenciesInfo {
        includeInApk = false
        includeInBundle = false
    }
}

dependencies {
    // Unit tests only; the app itself has no library dependencies.
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")  // a real org.json; android.jar only has stubs
}

kotlin {
    compilerOptions { jvmTarget.set(JvmTarget.JVM_17) }
}

val cargoBuild by tasks.registering(Exec::class) {
    description = "Cross-compiles the Rust engine bridge for ${abis.joinToString()}."
    inputs.dir(rootProject.file("rust/src"))
    inputs.dir(rootProject.file("../native/engine/src"))
    inputs.files(rootProject.file("rust/Cargo.toml"), rootProject.file("rust/Cargo.lock"))
    outputs.dir(jniOut)
    commandLine(listOf("sh", rootProject.file("build-native.sh").path, jniOut.get().asFile.path) + abis)
}

tasks.named("preBuild") { dependsOn(cargoBuild) }
