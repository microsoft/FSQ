# Platform Prerequisites

`pip install fsq-agent` installs supported Python Driver/Runtime packages. FSQ does not install, start, or modify browsers, applications, devices, ADB, Appium servers, or other host services.

## Web

Install a Chromium-family browser. Supported channels include `chromium`, Chrome stable/beta/dev/canary, and Edge stable/beta/dev/canary. If multiple channels are usable, select one in **Create / Run**, pass `--target-id` to `case create`, or pass `--device` to `case test`. Firefox and WebKit are outside this contract. Diagnosis neither installs nor starts a browser.

## Android

ADB and Node.js (`^20.19.0 || ^22.12.0 || >=24.0.0`) must be on `PATH`, `JAVA_HOME` and `ANDROID_HOME`/`ANDROID_SDK_ROOT` must point to valid JDK and Android SDK installations, the managed Appium 3.7.0 + UiAutomator2 8.7.0 runtime root (`~/.appium-connect-agent/`) must be initialized via `Runtime(LocalSettings()).install(InstallRequest())`, an online authorized device must be visible to an existing local ADB server, and the target application must already be installed. Device connection, managed runtime preparation, and authorization remain operator responsibilities; FSQ does not connect, authorize, or install devices, runtimes, or applications during readiness checks.

## Windows

Run on Windows with an existing application path and an interactive desktop session that can expose the target UI. The package includes pywinauto; application installation, startup prerequisites, permissions, and desktop-session availability remain operator responsibilities.

Windows Case workflows include application presets for Edge, Chrome, Edge Beta, Edge Dev, Edge Canary, Notepad, and Calculator. The application must already exist and be accessible in the selected interactive session.

`fsq sandbox` and Windows test commands selecting `--sandbox wsb` require Windows 11 24H2 or newer with the Windows Sandbox optional feature (`Containers-DisposableClientVM`) enabled. Restart Windows, launch Windows Sandbox once from the Start menu (or run `WindowsSandbox.exe`) so Windows installs and registers `wsb.exe`, then close that initial instance. Use an unlocked interactive host desktop and install the host Visual C++/MFC runtime DLLs (`mfc140u.dll`, `msvcp140.dll`, `vcruntime140.dll`, `vcruntime140_1.dll`).

Windows Sandbox provides one host slot. Compatible `case create` and `case test` attach to a healthy FSQ-managed instance. With no active Sandbox, they use a disposable instance. An unmanaged instance blocks execution and is not closed. Targets must be available in the guest or through an authorized mapping.

`fsq doctor --sandbox wsb` diagnoses host readiness and can reconcile known dead or expired managed state without starting a VM. `fsq sandbox status` checks an existing managed instance. See [managed Sandbox commands](cli-reference.md#managed-windows-sandbox).

## macOS

Run on macOS with full Xcode, Node.js (`^20.19.0 || ^22.12.0 || >=24.0.0`) on `PATH`, the managed Appium 3.7.0 + Mac2 driver runtime root (`~/.appium-connect-agent/`), and an existing application identified by bundle id, application path, or both. Command Line Tools alone are insufficient.

1. Install full Xcode from the Mac App Store, launch it once, and complete Apple's requested setup.
2. Select it as the active developer directory and accept its license when required. If Xcode is installed elsewhere, use that installation's `Contents/Developer` path:

   ```bash
   sudo xcode-select --switch /Applications/Xcode.app/Contents/Developer
   sudo xcodebuild -license accept
   ```

3. Ensure Node.js (`^20.19.0 || ^22.12.0 || >=24.0.0`) is on `PATH`, then initialize the managed Appium 3.7.0 runtime and official Mac2 driver once in the FSQ Python environment when needed:

   ```bash
   python -c "from appium_connect_agent.contracts import LocalSettings; from appium_connect_agent.runtime import InstallRequest, Runtime; Runtime(LocalSettings()).install(InstallRequest())"
   python -c "from appium_connect_agent.contracts import LocalSettings; from appium_connect_agent.runtime import Runtime; Runtime(LocalSettings()).ensure_managed_driver('mac2')"
   ```

4. Supply an installed bundle/executable or bundle ID to `fsq case create --platform macos --app APP` or the current project's `fsq.yaml`. For Microsoft Edge Stable, typical values are `/Applications/Microsoft Edge.app` and `com.microsoft.edgemac`. Run `fsq doctor --platform macos` for independent host checks.

If macOS prompts for Accessibility or Automation access during an actual test, grant only the permissions appropriate for the operator's environment. Doctor does not trigger those prompts or claim that permission state is ready. It reports full Xcode, the active developer directory, the managed Appium + Mac2 runtime, application path, and bundle identifier separately. Normal execution starts and stops its own managed loopback Appium process and Mac2 session on demand; FSQ does not install these dependencies, accept licenses, change system settings, grant permissions, start Appium, or launch the target during diagnosis.

Doctor does not authenticate interactively, invoke a model, launch a target, create an external session, or repair the host.

## iOS

Use a macOS host with full Xcode, Node.js on `PATH`, and the managed Appium runtime with the XCUITest driver installed. Run `fsq doctor --platform ios` for host checks. Select a booted Simulator or connected device in the UI, pass `--target-id UDID` to `case create`, or `--device UDID` to `case test`. Omission uses only a sole selectable choice; FSQ does not substitute for an unavailable explicit UDID.

For a Simulator, use an installed app or an exact local `.app` path. For a physical device, configure `xcode_org_id` and `xcode_signing_id` in the operator-local file `~/.fsq/ios-signing.yaml`; add `updated_wda_bundle_id` if required. The keys are top-level. Never put signing values in `fsq.yaml`, a goal, a Case, or chat. Simulator workflows do not read this file. If Appium cannot enumerate physical-device apps, provide the exact installed bundle ID and treat installation as unverified during preflight.
