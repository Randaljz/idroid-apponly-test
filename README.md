# idroid-apponly-test

Repo publik khusus uji coba boot app-only iDroid di GitHub Actions ARM64.

Hanya kode workflow dan skrip uji. Nol byte Apple, nol cache rootfs, nol token di repo ini. Firmware diunduh selektif saat run langsung dari CDN Apple ke runner dan dibuang bersama runner. Artifact hanya laporan teks/log.

Jalankan lewat Actions > App-only boot test > Run workflow.
