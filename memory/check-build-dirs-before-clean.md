---
name: check-build-dirs-before-clean
description: Before a clean build (gradlew clean, rm -rf build/dist), list the output folder for files the build didn't make; users drop files next to build outputs.
metadata:
  type: feedback
---

Before running anything that wipes a build folder (`gradlew clean`, `rm -rf build`, `cargo clean`, `dotnet clean`), list that folder and look for files the build did not produce. If one is there, move it out of the build folder first (or skip the clean) and tell the user.

**Why:** in one Android project the user copied a phone test log into the debug APK output folder (next to the APK I had pointed them to) and asked me to read it. My next `gradlew clean` deleted it; Gradle doesn't use the Recycle Bin, so only the copy on the phone survived.

**How to apply:** when a user file's path is inside a build output folder, copy it somewhere durable (an untracked folder in the repo, or the scratchpad) as soon as it's read, and prefer builds without `clean` unless a clean is needed.
