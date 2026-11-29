# Auditoria Técnica & Arquitetura (Fedora 45 / KDE / Wayland)

Este documento avalia os subsistemas atuais do `PyTinyTask-LINUX`, comparando os métodos usados hoje com as melhores alternativas disponíveis para **Fedora 45 + KDE Plasma + Wayland**, com foco em **performance, latência e precisão**.

---

## 1. Captura de Tela e Filmagem (`linuxio/screen.py`, `core/footage.py`)

### Estado atual
- **Método:** D-Bus `org.kde.kwin.Screenshot.screenshotFullscreen` (grava PNG em disco e lê via PIL), com fallback para `xdg-desktop-portal` Screenshot, `grim`, `ImageGrab` e `spectacle`.
- **Gargalo:** cada frame exige I/O de disco + encode/decode PNG (ou spawn de processo no `spectacle`), levando centenas de milissegundos por captura. Por isso `FOOTAGE_FPS = 3` em `core/footage.py`.
- **Custo adicional:** `screen.grab()` retorna `PIL.Image` e copia o buffer inteiro (`full.copy()`) quando `bbox is None`.

### Melhor alternativa no mercado (KDE/Wayland)
- **PipeWire ScreenCast (`org.freedesktop.portal.ScreenCast` + `libpipewire` / GStreamer):**
  - Solicita permissão uma única vez por sessão e mantém um stream persistente em memória compartilhada (DMA-BUF / MemFd).
  - **Ganho:** captura contínua a 30–60+ FPS com latência de **1–5 ms** por frame, zero subprocessos e zero PNG em disco.
  - **Impacto:** destrava `FOOTAGE_FPS` de 3 para 15–30+ FPS e acelera drasticamente o loop de visão computacional.
  - **Linguagem ideal:** **Rust** (`pipewire-rs` + `ashpd`) ou **C** expondo o último frame em buffer compartilhado / `numpy` array zero-copy para o Python.

---

## 2. Reconhecimento de Imagem (`core/vision_engine.py`, `core/image_matcher.py`)

### Estado atual
- **Método:** `cv2.matchTemplate` (`TM_CCOEFF_NORMED`) com busca hierárquica: downscale `0.5x` para ranquear candidatos e verificação em resolução cheia com canais RGB (`_fast_verified_match`), além de cache de templates preparados (`OrderedDict`) e early-exit multi-escala (`CLEAR_MATCH = 0.95` + `_good_sizes`).
- **Avaliação:** para UI estática e templates pixel-exatos/escalados, **o algoritmo atual já é muito competitivo** (~5–10 ms em 1080p na CPU porque o OpenCV já roda em C++ otimizado com SIMD).

### Onde melhorar
1. **Eliminar conversão `PIL.Image` -> `ndarray` -> `GRAY` a cada frame:** passar `ndarray` direto do backend de captura (ou cachear o frame convertido junto de `_last_frame` quando `max_age > 0`).
2. **Aceleração GPU / ROI:** se no futuro houver busca contínua em 4K, `cv2.UMat` (OpenCL) ou recorte estrito por `search_region` antes da conversão de cor reduz drasticamente a banda de memória.
3. **Alvos dinâmicos / texto:** `matchTemplate` não lida bem com rotação ou texto variável; para isso, futuras extensões podem usar ORB/AKAZE ou OCR leve (Tesseract/ONNX).

---

## 3. Renderização do Editor (`editors/vmm_canvas.py`, `native/src/lib.rs`)

### Estado atual
- **Método:** Tkinter / CustomTkinter rodando via **XWayland** (`DISPLAY`), com rasterização de segmentos de caminho acelerada em **Rust** (`pytinytask_render_paths` em `native/src/lib.rs`) e envio para o canvas via `ImageTk.PhotoImage`.
- **Avaliação:** dentro do Tkinter, delegar a rasterização para Rust já foi a escolha certa.
- **Limitação estrutural:** XWayland impõe cópia de buffers RGBA via X11 e pode sofrer com fractional scaling do KDE Plasma.
- **Alternativa futura:** para Wayland nativo + GPU 60 FPS sem XWayland, migrar a UI no futuro para **PySide6 (Qt 6 Wayland)** ou UI nativa em **Rust** (`egui` / `iced` / `slint`).

---

## 4. Captura e Injeção de Input (`linuxio/evdev_input.py`, `linuxio/uinput.py`, `linuxio/headless_sway.py`)

### Estado atual
- **Gravação global:** leitura direta de `/dev/input/event*` (`evdev`) em Python.
- **Playback global:** injeção de hardware virtual via `/dev/uinput` (`uinput.py`).
- **Playback isolado:** compositor Sway headless + helper em C (`linuxio/native/wayland-input.c`).
- **Avaliação:** `/dev/input` + `/dev/uinput` é a abordagem correta e de menor latência possível no Linux/Wayland para macros globais (não depende de X11/XTest e funciona em jogos com pointer lock).
- **Onde Rust ajuda:** mover o loop quente de leitura `evdev` + scheduler de playback de alta precisão para **Rust** elimina jitter do GIL do Python e reduz alocações por evento em macros longas com alta taxa de polling de mouse (1000 Hz+).

---

## 5. Correções de Base Aplicadas nesta Auditoria

1. **Ambiente Python 3.15 (`.venv`):** recriado o `.venv` com Python 3.15.2 do Fedora 45 (corrigindo o erro `libpython3.14.so.1.0` ausente) e instaladas as dependências de `requirements.txt` + `pytest`.
2. **`ui/modern_tinytask.py`:** `_schedule_main_scrollbar_update` agora trata `(AttributeError, tk.TclError)` com segurança.
3. **`linuxio/headless_sway.py`:** `_DetachedAppProcess.poll()` agora detecta grupos de processo cuja única entrada restante é um processo zumbi (`Z`), evitando timeout falso em `wait()`.
4. **`tests/test_action_validation.py`:** atualizadas as asserções de `relative_mouse_path` para refletir o modelo híbrido atual (cursor livre vs `pointer_locked`), alinhado com `core/action.py` e `tests/test_player_linux.py`.
