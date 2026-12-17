// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

public final class MacDesktopTest {
    private static void check(boolean cond, String msg) {
        if (!cond) throw new AssertionError(msg);
    }

    private static void checkEq(Object actual, Object expected, String msg) {
        if (actual == null ? expected != null : !actual.equals(expected)) {
            throw new AssertionError(msg + ": expected [" + expected + "] got [" + actual + "]");
        }
    }

    public static void main(String[] args) {
        // Default mode per Android API level
        check(MacDesktop.Mode.defaultModeForApi(26) == MacDesktop.Mode.MIRROR_SDK, "API 26");
        check(MacDesktop.Mode.defaultModeForApi(28) == MacDesktop.Mode.MIRROR_SDK, "API 28");
        check(MacDesktop.Mode.defaultModeForApi(29) == MacDesktop.Mode.VIRTUAL_SDK, "API 29");
        check(MacDesktop.Mode.defaultModeForApi(30) == MacDesktop.Mode.MIRROR_UHID, "API 30");
        check(MacDesktop.Mode.defaultModeForApi(34) == MacDesktop.Mode.MIRROR_UHID, "API 34");
        check(MacDesktop.Mode.defaultModeForApi(35) == MacDesktop.Mode.VIRTUAL_UHID, "API 35");
        check(MacDesktop.Mode.defaultModeForApi(36) == MacDesktop.Mode.VIRTUAL_UHID, "API 36");

        // API capability & supported mode boundaries
        check(!MacDesktop.Mode.supportsVirtualDisplay(28), "no virtual display on API 28");
        check(MacDesktop.Mode.supportsVirtualDisplay(29), "virtual display on API 29");
        check(!MacDesktop.Mode.supportsUhid(29), "no UHID on API 29");
        check(MacDesktop.Mode.supportsUhid(30), "UHID on API 30");
        check(!MacDesktop.Mode.supportsAudioForward(29), "no audio forward on API 29");
        check(MacDesktop.Mode.supportsAudioForward(30), "audio forward on API 30");
        checkEq(MacDesktop.Mode.supportedModesForApi(28).length, 2, "API 28 supported modes (MIRROR_SDK, EXTERNAL_DISPLAY)");
        checkEq(MacDesktop.Mode.supportedModesForApi(29).length, 3, "API 29 supported modes (+VIRTUAL_SDK)");
        checkEq(MacDesktop.Mode.supportedModesForApi(30).length, 4, "API 30 supported modes (+MIRROR_UHID)");
        checkEq(MacDesktop.Mode.supportedModesForApi(35).length, 5, "API 35 supported modes (+VIRTUAL_UHID)");
        check(MacDesktop.Mode.fromName("VIRTUAL_UHID", 28) == MacDesktop.Mode.MIRROR_SDK, "unsupported saved mode fallback API 28");
        check(MacDesktop.Mode.fromName("VIRTUAL_UHID", 29) == MacDesktop.Mode.VIRTUAL_SDK, "unsupported saved mode fallback API 29");

        // Default preset is AUTO and desktop input gating respects enabled flag
        MacDesktop.Config cfg = new MacDesktop.Config();
        check(cfg.preset == MacDesktop.Preset.AUTO, "default preset AUTO");
        check(cfg.videoCodec == MacDesktop.VideoCodec.H265, "default video codec H265");
        check(cfg.videoBitRate == MacDesktop.VideoBitRate.M40, "default video bitrate 40M");
        check(cfg.fullRangeColor, "default full-range BT.709 color enabled");
        check(!cfg.enabled, "disabled by default");
        check(!MacDesktop.effectiveHideOverlay(cfg), "hideOverlay gated off by default");
        check(!MacDesktop.effectiveNaturalScroll(cfg), "naturalScroll gated off by default");
        cfg.naturalScroll = true;
        check(!MacDesktop.effectiveHideOverlay(cfg), "hideOverlay gated off while disabled");
        check(!MacDesktop.effectiveNaturalScroll(cfg), "naturalScroll gated off while disabled");
        cfg.enabled = true;
        check(MacDesktop.effectiveHideOverlay(cfg), "hideOverlay active when enabled");
        check(MacDesktop.effectiveNaturalScroll(cfg), "naturalScroll active when enabled");
        cfg.enabled = false;
        check(!MacDesktop.effectiveHideOverlay(cfg), "hideOverlay disabled again");
        check(!MacDesktop.effectiveNaturalScroll(cfg), "naturalScroll disabled again");

        checkEq(MacDesktop.Preset.fromName(null), MacDesktop.Preset.AUTO, "fromName(null)");
        checkEq(MacDesktop.Preset.fromName("UNKNOWN"), MacDesktop.Preset.AUTO, "fromName(unknown)");

        // AUTO geometry resolution
        int[] autoPhone = MacDesktop.resolveGeometry(cfg, 1080, 2400, 420);
        checkEq(MacDesktop.panelSpec(autoPhone), "2400x1080@420", "AUTO portrait phone -> landscape");
        int[] autoSmall = MacDesktop.resolveGeometry(cfg, 800, 600, 240);
        checkEq(MacDesktop.panelSpec(autoSmall), "1920x1080@240", "AUTO small fallback");
        int[] auto4k = MacDesktop.resolveGeometry(cfg, 3840, 2160, 300);
        checkEq(MacDesktop.panelSpec(auto4k), "2560x1440@300", "AUTO 4K capped keeping 16:9");

        // Fixed presets
        cfg.preset = MacDesktop.Preset.FHD_16_9;
        checkEq(MacDesktop.panelSpec(MacDesktop.resolveGeometry(cfg, 1080, 2400, 420)),
                "1920x1080@160", "FHD 16:9");
        cfg.preset = MacDesktop.Preset.WQXGA_16_10;
        checkEq(MacDesktop.panelSpec(MacDesktop.resolveGeometry(cfg, 1080, 2400, 420)),
                "2560x1600@220", "WQXGA 16:10");

        // Custom resolution: portrait normalization, even rounding, bounds clamping
        cfg.preset = MacDesktop.Preset.CUSTOM;
        cfg.customWidth = 769;
        cfg.customHeight = 1365;
        int[] customLandscape = MacDesktop.resolveGeometry(cfg, 0, 0, 0);
        check(customLandscape[0] == 1364 && customLandscape[1] == 768,
                "custom portrait-to-landscape & even rounding");

        cfg.customWidth = 100;
        cfg.customHeight = 9999;
        int[] customClamped = MacDesktop.resolveGeometry(cfg, 0, 0, 0);
        check(customClamped[0] == MacDesktop.MAX_WIDTH && customClamped[1] == MacDesktop.MIN_HEIGHT,
                "custom landscape clamping");

        // Install commands per host OS (macOS includes adb prerequisite)
        checkEq(MacDesktop.HostOs.MACOS.installCommand(),
                "brew install scrcpy && brew install --cask android-platform-tools", "macOS install");
        checkEq(MacDesktop.HostOs.WINDOWS.installCommand(), "winget install Genymobile.scrcpy", "Windows install");
        checkEq(MacDesktop.HostOs.LINUX.installCommand(), "sudo apt install scrcpy", "Linux install");

        // Video codec & bitrate capability boundaries and fallback
        check(!MacDesktop.VideoCodec.AV1.isSupportedOn(33), "no AV1 on API 33");
        check(MacDesktop.VideoCodec.AV1.isSupportedOn(34), "AV1 on API 34");
        check(MacDesktop.VideoCodec.H265.isSupportedOn(26), "H265 on API 26");
        check(MacDesktop.VideoCodec.H264.isSupportedOn(26), "H264 on API 26");
        checkEq(MacDesktop.VideoCodec.supportedCodecsForApi(33).length, 2, "API 33 supported codecs (H265, H264)");
        checkEq(MacDesktop.VideoCodec.supportedCodecsForApi(34).length, 3, "API 34 supported codecs (+AV1)");
        check(MacDesktop.VideoCodec.fromName("AV1", 33) == MacDesktop.VideoCodec.H265, "AV1 fallback on API 33");
        check(MacDesktop.VideoCodec.fromName("AV1", 34) == MacDesktop.VideoCodec.AV1, "AV1 preserved on API 34");
        check(MacDesktop.VideoCodec.fromName(null, 35) == MacDesktop.VideoCodec.H265, "null codec fallback");
        check(MacDesktop.VideoCodec.fromName("UNKNOWN", 35) == MacDesktop.VideoCodec.H265, "unknown codec fallback");
        check(MacDesktop.VideoBitRate.defaultBitRate() == MacDesktop.VideoBitRate.M40, "default bitrate M40");
        check(MacDesktop.VideoBitRate.fromName("M24") == MacDesktop.VideoBitRate.M24, "fromName M24");
        check(MacDesktop.VideoBitRate.fromName("M60") == MacDesktop.VideoBitRate.M60, "fromName M60");
        check(MacDesktop.VideoBitRate.fromName("M80") == MacDesktop.VideoBitRate.M80, "fromName M80");
        check(MacDesktop.VideoBitRate.fromName(null) == MacDesktop.VideoBitRate.M40, "null bitrate fallback");
        check(MacDesktop.VideoBitRate.fromName("UNKNOWN") == MacDesktop.VideoBitRate.M40, "unknown bitrate fallback");

        // Command generation across OSes, modes, codecs, bitrates, and API levels
        cfg.preset = MacDesktop.Preset.FHD_16_9;
        cfg.mode = MacDesktop.Mode.VIRTUAL_UHID;
        cfg.hostOs = MacDesktop.HostOs.MACOS;
        cfg.forwardAudio = true;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 35),
                "scrcpy --new-display=1920x1080/160 --start-app=dev.idroid.panel --no-vd-system-decorations --fullscreen --keyboard=uhid --mouse=uhid --video-codec=h265 --video-bit-rate=40M --video-codec-options=color-range=1,color-standard=1,color-transfer=3 --shortcut-mod=ralt --stay-awake",
                "macOS VIRTUAL_UHID");

        cfg.hostOs = MacDesktop.HostOs.WINDOWS;
        cfg.forwardAudio = false;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 35),
                "scrcpy.exe --new-display=1920x1080/160 --start-app=dev.idroid.panel --no-vd-system-decorations --fullscreen --keyboard=uhid --mouse=uhid --video-codec=h265 --video-bit-rate=40M \"--video-codec-options=color-range=1,color-standard=1,color-transfer=3\" --shortcut-mod=rctrl --stay-awake --no-audio",
                "Windows VIRTUAL_UHID no-audio");

        cfg.hostOs = MacDesktop.HostOs.LINUX;
        cfg.mode = MacDesktop.Mode.MIRROR_UHID;
        cfg.turnScreenOff = true;
        cfg.forwardAudio = true;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 30),
                "scrcpy --fullscreen --keyboard=uhid --mouse=uhid --turn-screen-off --video-codec=h265 --video-bit-rate=40M --video-codec-options=color-range=1,color-standard=1,color-transfer=3 --shortcut-mod=rctrl --stay-awake",
                "Linux MIRROR_UHID");

        cfg.turnScreenOff = false;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 30),
                "scrcpy --fullscreen --keyboard=uhid --mouse=uhid --video-codec=h265 --video-bit-rate=40M --video-codec-options=color-range=1,color-standard=1,color-transfer=3 --shortcut-mod=rctrl --stay-awake",
                "Linux MIRROR_UHID screen-on");

        cfg.mode = MacDesktop.Mode.VIRTUAL_SDK;
        cfg.forwardAudio = false;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 29),
                "scrcpy --new-display=1920x1080/160 --start-app=dev.idroid.panel --no-vd-system-decorations --fullscreen --video-codec=h265 --video-bit-rate=40M --video-codec-options=color-range=1,color-standard=1,color-transfer=3 --shortcut-mod=rctrl --stay-awake",
                "Linux VIRTUAL_SDK API 29 omits --no-audio");

        cfg.mode = MacDesktop.Mode.MIRROR_SDK;
        cfg.turnScreenOff = true;
        cfg.forwardAudio = false;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 28),
                "scrcpy --fullscreen --turn-screen-off --video-codec=h265 --video-bit-rate=40M --video-codec-options=color-range=1,color-standard=1,color-transfer=3 --shortcut-mod=rctrl --stay-awake",
                "Linux MIRROR_SDK API 28 omits --no-audio");

        // H.264 compatibility, 24M bitrate, and default encoder color behavior
        cfg.mode = MacDesktop.Mode.VIRTUAL_UHID;
        cfg.hostOs = MacDesktop.HostOs.MACOS;
        cfg.forwardAudio = true;
        cfg.videoCodec = MacDesktop.VideoCodec.H264;
        cfg.videoBitRate = MacDesktop.VideoBitRate.M24;
        cfg.fullRangeColor = false;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 35),
                "scrcpy --new-display=1920x1080/160 --start-app=dev.idroid.panel --no-vd-system-decorations --fullscreen --keyboard=uhid --mouse=uhid --video-bit-rate=24M --shortcut-mod=ralt --stay-awake",
                "H264 24M without color options");

        // AV1 on API 34+ vs fallback on API 33, and higher bitrates (60M / 80M)
        cfg.videoCodec = MacDesktop.VideoCodec.AV1;
        cfg.videoBitRate = MacDesktop.VideoBitRate.M60;
        cfg.fullRangeColor = true;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 34),
                "scrcpy --new-display=1920x1080/160 --start-app=dev.idroid.panel --no-vd-system-decorations --fullscreen --keyboard=uhid --mouse=uhid --video-codec=av1 --video-bit-rate=60M --video-codec-options=color-range=1,color-standard=1,color-transfer=3 --shortcut-mod=ralt --stay-awake",
                "AV1 60M on API 34");
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 33),
                "scrcpy --new-display=1920x1080/160 --start-app=dev.idroid.panel --no-vd-system-decorations --fullscreen --keyboard=uhid --mouse=uhid --video-codec=h265 --video-bit-rate=60M --video-codec-options=color-range=1,color-standard=1,color-transfer=3 --shortcut-mod=ralt --stay-awake",
                "AV1 falls back to H265 on API 33");

        cfg.videoCodec = MacDesktop.VideoCodec.H265;
        cfg.videoBitRate = MacDesktop.VideoBitRate.M80;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 35),
                "scrcpy --new-display=1920x1080/160 --start-app=dev.idroid.panel --no-vd-system-decorations --fullscreen --keyboard=uhid --mouse=uhid --video-codec=h265 --video-bit-rate=80M --video-codec-options=color-range=1,color-standard=1,color-transfer=3 --shortcut-mod=ralt --stay-awake",
                "H265 80M");

        cfg.mode = MacDesktop.Mode.EXTERNAL_DISPLAY;
        checkEq(MacDesktop.buildCommand(cfg, 1080, 2400, 420, 35), "", "EXTERNAL_DISPLAY empty command");
    }
}
