#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Prune an app-only rootfs per file, after fwprep extraction.

Keeps only what boot + a foreground app plausibly touches:
- usr/libexec: binaries named by the kept launchd jobs (core-keep labels
  read from the root's own launchd.plist) plus guest helpers.
- Fonts: SF/Helvetica/LastResort core set; emoji and other scripts go.
- Framework resources: drop non-English .lproj bundles.
- System/Library/Caches: drop (regenerated).
Prints before/after bytes per area. Deleting is the point; the rootfs is
rebuilt from Apple's CDN, nothing here is a source of truth.
"""
import os, plistlib, shutil, sys

KEEP_LABELS = """com.apple.SpringBoard com.apple.backboardd com.apple.runningboardd
com.apple.logd com.apple.UserEventAgent-System com.apple.containermanagerd
com.apple.configd com.apple.distnoted.xpc.daemon com.apple.fseventsd
com.apple.mobile.keybagd com.apple.mobile.usermanagerd
com.apple.MobileFileIntegrity com.apple.powerd com.apple.powerexceptionsd
com.apple.timed com.apple.syslogd com.apple.securityd com.apple.tccd
com.apple.trustd com.apple.notifyd com.apple.cfprefsd.xpc.daemon.system
com.apple.lsd com.apple.mDNSResponder.reloaded com.apple.audiomxd
com.apple.iconservices.iconservicesagent com.apple.pluginkit.pkd
com.apple.fonts.fontservicesd com.apple.filesystems.apfs_iosd
com.apple.ClarityBoard com.apple.checkerboard
com.apple.devicerecoveryassistant com.apple.dhcp6d com.apple.sntpd
com.apple.bluetoothd com.apple.wifid com.apple.WirelessRadioManager
com.apple.PerfPowerServices com.apple.seld com.apple.aonsensed
dev.idroid.installd""".split()

def size(p):
    total = 0
    for dp, _, fns in os.walk(p):
        for fn in fns:
            try: total += os.lstat(os.path.join(dp, fn)).st_size
            except OSError: pass
    return total

def rm(p):
    if os.path.islink(p) or os.path.isfile(p): os.unlink(p)
    elif os.path.isdir(p): shutil.rmtree(p, ignore_errors=True)

def main(root, mode="all"):
    def report(tag):
        for rel in ["System", "private", "usr", "sbin"]:
            p = os.path.join(root, rel)
            if os.path.exists(p): print(f"{tag} {rel} {size(p)}")
        print(f"{tag} total {size(root)}")
    report("before")

    # Kept daemon program paths from the root's launchd job cache.
    keep_prog = set()
    cache = os.path.join(root, "System/Library/xpc/launchd.plist")
    try:
        with open(cache, "rb") as f: doc = plistlib.load(f)
        # Every job still in the cache can be exec'd by launchd: daemons
        # pruned to core-keep by fwprep, but LaunchAgents/XPC services were
        # NOT pruned, so their programs must survive too. Deleting agent
        # programs made launchd reboot pid1 (exit 0x5200, run 51270605017).
        for section in ("LaunchDaemons", "LaunchAgents", "XPCServices",
                        "AppExtensions"):
            jobs = doc.get(section, {})
            if not isinstance(jobs, dict): continue
            for job in jobs.values():
                if not isinstance(job, dict): continue
                if section == "LaunchDaemons" and job.get("Label") not in KEEP_LABELS:
                    continue
                prog = job.get("Program") or (job.get("ProgramArguments") or [None])[0]
                if prog: keep_prog.add(prog.lstrip("/"))
                bundle = job.get("BundleProgram")
                if bundle: keep_prog.add(bundle.lstrip("/"))
    except Exception as e:
        print("launchd.plist unreadable, libexec untouched:", e)
    # Helpers launchd/xpc exec without a job entry of their own.
    for helper in ("xpcproxy", "launchd", "logd_helper", "diagnosticd",
                   "containermanagerd", "sandboxd", "watchdogd"):
        keep_prog.add("usr/libexec/" + helper)
    print("keep programs:", len(keep_prog), "mode:", mode)
    if keep_prog and mode in ("all", "libexec"):
        libexec = os.path.join(root, "usr/libexec")
        for name in os.listdir(libexec):
            rel = "usr/libexec/" + name
            if rel not in keep_prog and name not in ("idroid-installd", "idroid-dns"):
                rm(os.path.join(libexec, name))

    # Fonts: core Latin set only.
    fonts = os.path.join(root, "System/Library/Fonts")
    if mode in ("all", "fonts") and os.path.isdir(fonts):
        for dp, dns, fns in os.walk(fonts, topdown=False):
            for fn in fns:
                if not fn.startswith(("SF", ".SF", "Helvetica", ".Helvetica",
                                      "LastResort", "NewYork", ".NewYork")):
                    rm(os.path.join(dp, fn))

    # Framework resources: English/Base localizations only.
    for base in (["System/Library/Frameworks", "System/Library/PrivateFrameworks",
                 "System/Library/CoreServices"] if mode in ("all", "lproj") else []):
        top = os.path.join(root, base)
        if not os.path.isdir(top): continue
        for dp, dns, _ in os.walk(top):
            for dn in list(dns):
                if dn.endswith(".lproj") and dn not in ("en.lproj", "Base.lproj", "en_US.lproj"):
                    rm(os.path.join(dp, dn)); dns.remove(dn)

    caches = os.path.join(root, "System/Library/Caches")
    if mode in ("all", "caches") and os.path.isdir(caches):
        for name in os.listdir(caches):
            if name != "idroid":  # registry.bin lives here; boot needs it
                rm(os.path.join(caches, name))
    report("after")

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "all")
