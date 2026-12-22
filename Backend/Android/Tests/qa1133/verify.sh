#!/usr/bin/env bash
set -euo pipefail
root="$(pwd)"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
javac --release 17 -d "$tmp"   "$root"/Frontend/android/app/src/main/java/com/lalune/lalune/*.java   "$root"/Backend/Android/Tests/{LocalOwnershipTest,NetworkRecoveryStateTest,PhysicalNetworkObservationTest}.java
for t in LocalOwnershipTest NetworkRecoveryStateTest PhysicalNetworkObservationTest; do
  java -cp "$tmp" com.lalune.lalune.$t
done
mkdir -p "$tmp/tests"
cp "$root"/Backend/Android/Tests/qa1133/tests/* "$tmp/tests/"
cd "$tmp"
python3 tests/build-harness.py "$root"
kotlinc -nowarn lab-out/Harness.kt -include-runtime -d "$tmp/local-ui.jar"
java -jar "$tmp/local-ui.jar"

