# Integration candidate — routing files and beta updates

Base: upstream main `da1d0163535ab42e934216f2dee98810664751c7` (same commit on user fork main). Common ancestor with earlier QA is `3bc82b38e5c9593bb2df7c0904dab7ddafe178ec`. A direct merge of the Android QA candidate produced 44 conflicts spanning newer transport, iOS and release logic. This branch deliberately integrates compatible changes rather than overwriting Vlad's newer code.

## Provenance

Upstream main already contains the earlier panel, kill switch, update and glass presentation changes (`1d248ea`, `4b49957`), as well as newer iOS KDF handling and release gates. Preserve those. Selected compatible fork changes: unified themes (`feaa5dd`), test image disposal (`7c039c4`), Android default-network observer (`1f76339`), Android 7 LocalSocket compatibility (`23ee7e1`, preserving new peer credentials), and quick settings tile long press (`294c7b6`). Earlier QA-only offline/regression diagnostics and `542aea9` (staging-only lifecycle changes conflicting with the new packet pool and Ready semantics) are not activated in the integrated runtime. Do not copy old version stamps, signing logic, provider credentials or test network endpoints. Upgrade/reconnection and physical device testing are still required.

## Routing file

Settings → Маршрутизация VPN → Импорт правил / Экспорт правил. The JSON file contains only `format: lalune-routing-rules`, `version: 1`, `ip: {mode, entries}`, optionally `iosDomains` and `android: {mode, packages}`. `blacklist` means exclusion; `whitelist` means inclusion. Nothing else is exported. Import validates format, version, sizes, every entry and target capabilities before showing confirmation. Missing sections leave current settings intact. Confirming stages only selected routing fields, and the normal Save action commits settings atomically. Invalid files/cancel do not modify current policy. Cross-platform policies which cannot be represented are rejected; there is no silent allow/deny conversion. Local import/export deliberately excludes unsupported router storage. The UI shows current unsaved routing fields on export.

## Update channel

The existing upstream release-selection logic from `04e98d5` is retained. The stable channel is the default; enabling Бета-релизы and saving opts into previews. Android/iOS JSON persistence and typed Desktop/OpenWRT serializers now consistently preserve the boolean. A disabled switch suppresses beta selection after saving, not merely a visual state.

## Validation

Offline Dart 3.13.4 codec smoke passed round-trip, Unicode domains, duplicate removal and eight malformed addresses. Other tests included in `qa-routing-beta-integration.yml`: Flutter settings, routing import/export, release selection, theme widgets, native Rust default/save/reload, Java network-state transitions, and unsigned-for-release Android **debug** compilation. It creates no release and makes no live VPN connections. A debug artifact is not an update to a production APK with a different signature. Local Flutter bootstrap was unavailable; CI is required to verify full integration. No physical device testing is claimed.


## Complete Android candidate

The branch-only workflow `full-android-integration-candidate.yml` builds the same native core set as current upstream Android CI, from the pinned release manifests, for arm64-v8a, armeabi-v7a and x86_64. It stamps proposed prerelease base 1.2.9 (1002009) with an exact source SHA suffix and selects the user fork as its update repository. The signing step uses the existing Android CI signing configuration only, without generating keys or exposing credentials. Release readiness requires an exact verified package/version, all 30 required core binaries and ELF architectures, embedded notices, APK signing certificate and version continuity against pinned published fork APKs, and SHA-256 manifest. Different historical application IDs are separately reported; they do not represent an in-place update. If the existing signing configuration is missing, a separately marked unsigned build can be retained for development only, and the release gate fails. No publication or tag creation is part of the build workflow. No device or live VPN testing is implied.


## Historical Android application IDs

The independent inspection of the actual published 1.1.25, 1.1.32 and 1.1.33 Android APKs established that the fork's Honor builds use `com.lalune.lalune.test`; J5 uses `com.lalune.lalune.j5`. The first full unsigned universal APK was built as the upstream ordinary package `com.lalune.lalune`, so it is **not** a compatible upgrade and will not be published. The two compatibility variants are rebuilt from source with the original package IDs, keep version 1.2.9/1002009, and reuse only the exact independently verified native binary payload from the first full CI artifact. Test variant is universal (30 cores across arm64-v8a, armeabi-v7a, x86_64), J5 retains its ARMv7 package (10 cores). The native binaries are extracted and validated against immutable pinned SHA-256 values before Gradle builds a fresh APK; the existing APK itself is never rewritten. Include only the compatible signed variants in the eventual Android prerelease.

The updater now derives the Android asset from the installed package ID instead of the device ABI, validates the configured release repository, filters out releases without the corresponding file, and retains the native package/certificate verification. Upstream ordinary package remains tied to the upstream repository; the fork's compatibility packages use the fork. Production APK/signature compatibility with upstream is not claimed.
