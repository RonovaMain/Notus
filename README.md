<div align="center">

<img src="assets/icon-512.png" alt="Notus Logo" width="120" height="120">

# Notus

**Private offline chat for GGUF language models — built for old hardware**

*Version 0.8.3 • Author: [Ronova](https://github.com/RonovaMain)*

[English](README.md) • [Русский](README_RU.md)

</div>

---

**Notus** is a graphical interface (PyQt6) for `llama-server` from [llama.cpp](https://github.com/ggml-org/llama.cpp). It runs on CPUs **without AVX2** (AMD FX, Sandy/Ivy Bridge…) and on GPUs from any vendor (NVIDIA, AMD, Intel) through the universal **Vulkan** backend, where Ollama and LM Studio refuse to start. Nothing leaves your computer: no telemetry, the server listens on `127.0.0.1` only.

---

## Key features

- **Any GGUF model** — add files, scan folders or drag & drop. Model files stay where they are.
- **One-click switching and unloading** to free RAM / VRAM, plus configurable auto-unload when idle.
- **Per-model settings** — context, max tokens, sampling (temperature, top-p, top-k, min-p, repeat penalty), seed, system prompt, GPU layers, threads, batches, Flash Attention, KV-cache type, mmap / mlock, chat template, extra `llama-server` arguments.
- **Memory planner** — VRAM / RAM bars and automatic GPU-layer calculation; if Vulkan runs out of memory Notus lowers the layers and retries.
- **Streaming chat** with Markdown, LaTeX math, stop / regenerate and tokens-per-second.
- **Code-friendly answers**
  - *Copy* at the top of every code block and *Copy* under the whole answer (code included).
  - *Save* a block as a file — the file name is detected from the answer (`**app/Main.kt**`, `` ```python title="x.py" ``, a first-line comment…).
  - *Save as ZIP* packs all named code blocks of an answer into one archive.
- **Projects as a file tree** — attach a `.zip`, `.tar.gz` or drag a whole **folder** into the window (or use the 📁 button). Choose:
  - **File tree** — the model sees only the structure (cheap on small contexts) and asks for what it needs with `[[open: path/to/file]]`; Notus reads those files straight from the archive and sends them back automatically (nothing is extracted to disk). The tree stays in the prompt even when old messages are dropped.
  - **Whole archive as text** — for small projects.
  - `.git`, `node_modules`, build output and binaries are hidden automatically.
  - **Settings → Projects → "Give the model access to the attached project"** (on by default). Off = the model only sees the tree and asks you to send files, which saves context.
- **Attachments** — images (vision models), PDF, DOCX and any text / code file (UTF-8, UTF-16, Windows-1251).
- **Assistants**, thinking on/off, **vision** — optional modules that cost nothing when disabled.
- **Sharing** — OpenAI-compatible API plus a mobile web chat for your phone or laptop (copy / save / ZIP buttons included).
- **[Notus Link](https://github.com/RonovaMain/Notus-Link)** — the Android app for your phone (separate project). «Remote & API» shows a QR code with address and key; the app also finds the computer by itself (UDP discovery on port 47862), keeps chats on the phone and can let the PC generate an answer in the background while the phone sleeps.
- **System tray** — the close button hides Notus to the tray, so the API and the web chat keep working for VS Code, scripts and browsers while the window is closed. Click the tray icon (or «Open Notus») to bring the window back, «Quit Notus» to exit. Switch it off in Settings.
- **12 themes** (navy, graphite, ash, AMOLED, ocean, forest, rose, aurora gradient, violet night + light: cloud, cream, classic) with a matching accent colour, applied instantly; the web chat wears the same theme. English / Russian UI.

## Downloads

Every push to `main` builds installers with GitHub Actions and attaches them to the release `v<version>`:

| OS | File | Notes |
|---|---|---|
| **Windows 10/11 x64** | `Notus-Setup-<ver>.exe` | Per-user installer, Desktop and Start-menu shortcuts. Vulkan runtime and Visual C++ are bundled. |
| **Linux x86_64** | `Notus-<ver>-linux-x86_64.run` | Self-extracting: `chmod +x *.run && ./Notus-*.run --run` |
| **Linux x86_64** | `Notus-<ver>-linux-x86_64.tar.gz` | Portable, all settings stay in the folder (`portable.flag`). |

Linux builds need glibc ≥ 2.35 and X11/Wayland and run on the CPU only. GPU support needs a Vulkan-capable card and current drivers; without them Notus falls back to the CPU.

## Run from source

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# put llama-server(.exe) with Vulkan support and its DLLs into ./backend
# or set NOTUS_BACKEND=/path/to/folder
python run_notus.py
```

Tests (no Qt and no display needed): `python tests/smoke_mock.py`, `python tests/test_projects.py`, `python tests/test_codeblocks.py`.

## Support

You can support my projects on **[Boosty](https://boosty.to/ronovamain/donate)**.

## License

**GPL-3.0** (PyQt6 is GPL-3.0). `llama.cpp` is MIT.

Developer: **Ronova** — [GitHub](https://github.com/RonovaMain)

## Encryption and security

When sharing is open to the local network, Notus answers on one port both over plain HTTP and over **TLS** (the first byte decides). The certificate is self-signed, created once in the data folder; its SHA-256 fingerprint is shown **in full** on the «Remote & API» page (4 lines of 8 bytes, with a Copy button) and stored in the QR code. Notus Link pins that fingerprint (like an SSH host key), so nobody on the Wi-Fi can pose as your computer.

- **Accept only encrypted connections** from other devices is **on by default** (this computer itself is exempt, so local tools keep working). Browsers warn about the self-signed certificate: that is expected.
- The access key is compared in constant time; 8 wrong keys within a minute pause that address for a minute (HTTP 429). Without a key, CORS is closed so no web page can use your model.
