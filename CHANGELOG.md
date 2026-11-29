# Changelog — Melhorias aplicadas a partir do PyTinyTask-WINDOWS

Este documento registra as melhorias verificadas no histórico de `PyTinyTask-WINDOWS` (a partir do snapshot `0851b0b`) que são aplicáveis ao `PyTinyTask-LINUX` e foram portadas sem alterar a versão de Windows.

---

## 0. AppImage autocontida e portável (novembro de 2026)

### 0.1 Correção do `ModuleNotFoundError: No module named 'PIL'` no CachyOS/Arch
- **Sintoma:** a AppImage quebrava em `linuxio/headless_capture.py` ao importar `PIL` quando era executada fora da distro em que foi construída.
- **Causa raiz (3 defeitos independentes, todos provados em containers Arch/Ubuntu/Fedora):**
  1. O `python3 -m venv --copies` só copia o lançador de ~11 KB, que liga contra o `libpython` do host e lê a stdlib do host — nenhuma das duas existe em outra distro. O `AppRun` então caía no `exec python3` do sistema, sem `PIL`.
  2. No Fedora, `pip` instala pacotes com extensão C em `usr/venv/lib64/...`, caminho que só o Python do Fedora procura (Arch/Debian usam `lib/`). `PIL`/`numpy`/`cv2` ficavam invisíveis para qualquer outro interpretador.
  3. O prefixo `/usr` é compilado dentro do binário Python; sem `PYTHONHOME` próprio ele sempre procuraria a stdlib do host.
- **Alteração (`packaging/build-appimage.sh` reescrito):** a AppImage agora embarca o runtime Python completo (interpretador, `libpython`, stdlib, `lib-dynload`, Tcl/Tk e bibliotecas X11/fontes), espelhando o layout `<platlibdir>/pythonX.Y` que o próprio interpretador espera; `pip --target` força tudo para `site-packages` exportado via `PYTHONPATH` (o `site.py` patcheado do Debian/Ubuntu nunca adiciona `site-packages` de prefixo customizado); todos os ELF recebem RPATH `$ORIGIN`-relativo; o `AppRun` não tem mais fallback para o Python do sistema.
- **Guardas de build:** o script falha (em vez de gerar artefato quebrado) se o Python embutido não importar `PIL`/`numpy`/`cv2`/`customtkinter`/`tkinter`, se faltar extensão C da stdlib ou se sobrar `=> not found` em qualquer binário embarcado. Todas as sondas de Tcl/Tk rodam headless (build em CI sem display funciona).
- **Validação empírica:** AppImages construídas no Fedora 45 (Tk 9.0) e no Ubuntu 22.04 (Tk 8.6, glibc 2.35) bootam e passam `--doctor` dentro de Arch real; a cadeia exata do traceback do usuário (`ui → modern_tinytask → headless_sway → headless_capture → PIL`) importa com sucesso.
- **Nota de suporte:** o piso de glibc é o do host de build — releases oficiais (CI em Ubuntu 22.04) cobrem Debian/Ubuntu/Arch/Fedora; uma AppImage construída localmente no Fedora 45 exige glibc ≥ 2.38 no host de execução.
- **Alteração (`linuxio/doctor.py`):** mensagens de correção não presumem mais Fedora/`install.sh` de código-fonte; apontam para o setup de permissões do próprio app (pkexec) e para o gerenciador de pacotes da distro do usuário. Testes atualizados (`tests/test_linuxio_doctor.py`).
- **CI (`.github/workflows/release-appimage.yml`):** instala `python3-dev` e `patchelf`.

---

## 0.2 Correções no first-run do CachyOS/GNOME (novembro de 2026)

### 0.2.1 "Enable Global Input" falhava com `install: ... Permissão negada`
- **Causa (provada):** dentro de uma AppImage montada, os arquivos vivem num filesystem FUSE que o kernel restringe ao uid que montou — o acesso de **root** é negado *antes* da checagem de permissões (nem `CAP_DAC_OVERRIDE` ajuda). O script elevado via `pkexec` rodava `install` apontando direto para `/tmp/.mount_XXX/app/packaging/...` e morria no primeiro `stat`.
- **Correção (`linuxio/first_run.py`):** `apply_input_rules()` agora cria cópias legíveis em `$TMPDIR/pytinytask-rules-XXXX` (filesystem normal) e o script do `pkexec` referencia essas cópias; o staging é removido após a execução. Testes: `tests/test_first_run.py::test_apply_input_rules_stages_readable_copies_for_elevation`.

### 0.2.2 "Install GNOME Extension" não ativava no GNOME 50/51 (Arch/CachyOS)
- **Causa (medida):** o `metadata.json` da extensão declarava `shell-version: 45..49`; o CachyOS roda GNOME Shell **51.1** e o GNOME recusa carregar extensão incompatível (estado `INCOMPATIBLE`) — o "log out and back in" nunca resolvia.
- **Correções:**
  - `metadata.json` agora declara `45..51` e `install_extension()` patcheia a cópia instalada com a versão do GNOME Shell do host (`gnome-shell --version`), o que mantém a extensão funcionando em versões futuras sem rebuild.
  - `extension_enabled()` classificava `INACTIVE` como habilitada (substring `ACTIVE`) e tratava `INCOMPATIBLE`/`ERROR`/`OUT_OF_DATE` como "desconhecido" — a UI nunca oferecia conserto. Agora existe `extension_state()` com classificação explícita por estado, e `SetupStatus.needs_gnome_extension` ativa o botão de reinstalar sempre que a extensão instalada não está utilizável.
  - Mensagens do `setup_dialog` e do `get_bridge()` agora distinguem: não instalada / desabilitada / incompatível (pede reinstall) / erro de carga (com comando de diagnóstico no journalctl).
- **Verificação de compatibilidade de API:** todas as APIs usadas (`global.get_pointer`, `global.get_window_actors`, `Meta.Window.*`, `Main.activateWindow`, `Main.layoutManager`) existem na branch `main` do gnome-shell/mutter (GNOME 51/52) — conferido no código-fonte.
- **Testes:** `tests/test_linuxio_gnome.py` (parsing de estado, patch de versão, metadata válido) e `tests/test_first_run.py`.

---

## 0.3 Captura sem flash no GNOME, PipeWire ScreenCast e atualização da extensão GNOME (novembro de 2026)

### 0.3.1 Eliminação do flash de print e som de câmera no GNOME Wayland
- **Causa raiz (provada no código-fonte do `gnome-shell` e `gnome-screenshot`):**
  - `org.gnome.Shell.Screenshot` restringe callers por allowlist (`DBusSenderChecker`), retornando `AccessDenied` para apps comuns.
  - A cadeia caía em `imagegrab`/`gnome-screenshot -f`, que chama `screenshot_backend_shell_get_pixbuf` com `flash = TRUE` fixo.
- **Solução:**
  - `packaging/gnome-extension/pytinytask-bridge@pytinytask.org/extension.js`: novo método D-Bus `CaptureScreen(include_cursor) -> (success, png_path)` usando `Shell.Screenshot` (`screenshot_stage_to_content()` + `composite_to_stream()`) dentro do processo do Shell, sem criar `Flashspot` nem tocar som. O PNG é gravado em `$XDG_RUNTIME_DIR` e apenas o caminho cruza o D-Bus (evita limite de tamanho de mensagem do `dbus-daemon`).
  - `linuxio/gnome.py`: `GnomeBridge.capture_screen()` lê o PNG, converte para RGB e remove o arquivo temporário.
  - `linuxio/screen.py`: novo backend `gnome_bridge` como 1ª opção no GNOME; remoção de `gnome-screenshot` e `imagegrab` da cadeia automática no GNOME Wayland (evita flash e frames pretos de XWayland); backoff de 5 s em falhas e registro de `AccessDenied` em `_methods_tried`.

### 0.3.2 PipeWire ScreenCast como 2ª opção no GNOME (~7 ms/frame)
- **Correção (`linuxio/pipewire_capture.py`):** `out_fds.steal()` substituído por `out_fds.get(fd_idx)` (estava matando o worker PipeWire); adicionado latch `_denied` (`deny_latched()`) para não reabrir o diálogo do portal após recusa.
- **Validação (`linuxio/screen.py`):** `_grab_pipewire_checked()` valida a geometria contra o desktop virtual (aceitando exato e HiDPI 2×) e entra como 2ª opção na cadeia GNOME (`["gnome_bridge", "pipewire", "gnome_shell", "portal", "grim"]`).

### 0.3.3 Detecção e atualização de extensão GNOME obsoleta
- **Sintoma:** usuários que já tinham a extensão de uma versão anterior recebiam `org.pytinytask.GnomeBridge is not active` ou mensagem genérica pedindo apenas re-login, sem indicar que a extensão instalada estava desatualizada.
- **Correções:**
  - `linuxio/gnome.py`: `extension_outdated()` compara o `extension.js` instalado com o bundled; `repair_extension()` reinstala e habilita a extensão pedindo logout/login (verificado no `gnome-shell` 48 que `ReloadExtension` é `NOT_SUPPORTED` e `disable/enable` reutiliza o módulo JS em cache); `get_bridge()` verifica `extension_outdated()` antes dos estados de desabilitada/incompatível.
  - `linuxio/first_run.py` e `ui/setup_dialog.py`: `SetupStatus.gnome_extension_outdated` sinaliza a necessidade de atualização e o diálogo **Desktop Setup** exibe `"Update needed (older version installed)"` com botão **Update**.
- **Testes:** `tests/test_linuxio_gnome_capture.py`, `tests/test_linuxio_gnome.py`, `tests/test_linuxio_xkb_screen_uinput.py` e `tests/test_first_run.py` atualizados.

---

## 0.3 Correções GNOME no runtime (novembro de 2026) — 7 relatos do CachyOS/GNOME 51

### 0.3.1 Ecrã piscava durante gravação de footage e macros com detecção de imagem
- **Causa (medida):** footage captura 3 fps (`FOOTAGE_FPS = 3`) e cada frame chama `screen.grab()`. Na GNOME a ordem de captura começava em `portal` (um diálogo de confirmação por captura — inutilizável) e caía para o CLI `gnome-screenshot -f`, que pede ao Shell `Screenshot(flash=TRUE)` — o flash branco e o som de câmara (`screen-capture.oga`) tocavam 3× por segundo.
- **Correção (`linuxio/screen.py`):** novo backend `gnome_shell` que chama `org.gnome.Shell.Screenshot.Screenshot(include_cursor=false, flash=false, …)` diretamente por D-Bus (`minidbus`, sem dependências novas). O flash é argumento da API — verificado no código-fonte do Shell (`js/ui/screenshot.js`, `_flashAsync` só corre quando `flash` é true). A ordem GNOME passa a `gnome_shell → portal → grim → …`; o CLI com flash é último recurso. No KDE a ordem própria foi mantida.
- **Testes:** `tests/test_linuxio_gnome_capture.py` (bus D-Bus real com dbus-daemon: verifica `flash=false` exato, limpeza dos ficheiros temporários, ordem de métodos, ausência do Shell) + atualização do teste de ordem em `test_linuxio_xkb_screen_uinput.py`.

### 0.3.2 Rato gravava no sítio errado ("começa no lugar errado, movimentos diferentes")
- **Causa (medida em código e teste):** sem o feed do cursor do compositor, o gravador partia do **centro do ecrã** e integrava deltas *raw* do evdev como se fossem pixels. Deltas raw são unidades do dispositivo **sem aceleração** — o caminho gravado nunca coincide com o que o utilizador percorreu.
- **Correção:** o gravador recusa gravar rato sem o feed em vez de gravar um macro errado que parece correto. `cursor_feed_required_error()` (novo, `linuxio/compositor.py`) explica o porquê e a ação por desktop (GNOME: instalar/ativar a extensão; KDE: bridge do KWin). Falhas ao iniciar um feed existente dão o mesmo erro claro. Gravação só de teclado continua a funcionar sem feed. O health check deixa de logar "less precise" e abre o assistente de setup; a legenda "Approximate cursor" foi removida.
- **Testes:** `tests/test_recorder_linux.py` substitui o teste que consagrava o dead reckoning por dois: recusa com erro acionável (nada gravado) e teclado-only funciona sem feed; verificado também que falhas repetidas não vazam subscrições/workers.

### 0.3.3 Rato ficava totalmente bloqueado durante a reprodução
- **Causa:** o player fazia `EVIOCGRAB` em **todos** os dispositivos de apontador físicos durante toda a reprodução (`_set_physical_pointer_suppressed`).
- **Correção (decisão do utilizador):** mecanismo removido. A reprodução controla um dispositivo virtual uinput próprio, que continua a puxar o cursor para os pontos exatos do macro; o rato físico nunca é capturado e o utilizador mantém controlo (a próxima ação do macro recoloca o cursor).
- **Testes:** `tests/test_player_linux.py::test_play_does_not_grab_physical_pointer_devices` (prova que `play()` nunca chama `grab/release_pointer_devices`).

### 0.3.4 Zoom enorme no seletor de imagem (QuickScreenPicker)
- **Causa (medida):** o Tk corre sobre XWayland (`tk windowingsystem: x11`) e dimensiona janelas em pixels crus sem recortar ao ecrã. Quando o layout de monitores é desconhecido, a captura usa o fallback 1920×1080; numa tela menor o overlay transbordava e o utilizador via só um canto ampliado da captura, com os cliques a cair fora.
- **Correção (`editors/quick_capture.py`):** `fit_overlay_to_screen()` dimensiona o overlay pelo ecrã que o Tk realmente vê (`winfo_screenwidth/height`), nunca amplia uma captura que já cabe, e `to_logical_bounds()` converte o retângulo escolhido de volta ao espaço lógico do compositor — o template é recortado sempre da captura original, pelo que a escala da vista não altera a detecção de imagem.
- **Testes:** `tests/test_quick_capture.py` (fallback 1920×1080 em tela 1366×768, nunca amplia, roundtrip lógico com vista reduzida 2×, rects degenerados).

### 0.3.5 "Sway is required" sem opção de instalar
- **Causa:** `HeadlessSwaySession.start()` apenas lançava o erro; o build do Sway privado existia só como script local fora da app.
- **Correção:** o AppImage agora embarca `packaging/build-pytinytask-sway.sh` + Containerfile + patches (verificado: o script embarcado compila wlroots 0.19.3/Sway 1.11 e instala em `~/.local/share/pytinytask/sway`). `private_sway_missing_error()` produz a mensagem acionável com o comando exato; na falha, a UI mostra um diálogo com **botão "Copy build command"** em vez de um erro seco. O `doctor` mantém a orientação.
- **Testes:** caminho de erro simulado sem Sway (mensagem contém comando executável) e resolução do comando dentro de layout AppDir simulado.

### 0.3.6/0.3.7 Janela "teleportava" para a esquerda / abria no 2.º monitor
- **Causa:** não havia persistência de geometria — `geometry("360x680")` (só tamanho) deixava o compositor escolher posição/monitor a cada arranque.
- **Correção:** `window_geometry` é gravado no `config.json` ao fechar e restaurado no arranque; posições negativas (monitor à esquerda/acima) sobrevivem ao roundtrip; geometria guardada que já não intersete nenhum monitor atual (mudança de resolução/layout) é ignorada de propósito — volta ao placement do compositor. Uma janela intencionalmente no 2.º monitor continua a reabrir no 2.º monitor.
- **Testes:** `tests/test_ui_window_geometry.py` (8 casos: restauro, negativos, monitor removido, abaixo do mínimo, malformado, 2.º monitor, fatia fora do ecrã).

### Validação desta ronda
- Suite: **419 passed, 1 failed** — a falha é a pré-existente conhecida (`test_action_validation` timeout=0 → 30.0, mudaria semântica de macros; decisão pendente do utilizador). Baseline anterior: 402+1.
- AppImage reconstruída (101 MB) e verificada num container **Arch real**: `--doctor` headless corre; todos os módulos alterados importam e expõem as novas APIs dentro da AppImage.
- O script de build do Sway privado embarcado foi executado a partir do layout do AppDir e produziu `~/.local/share/pytinytask/sway/install/bin/sway` funcional.

### 0.3.8 Crash ao abrir a AppImage no CachyOS (`'<' not supported between int and NoneType`)
- **Causa (reproduzida em CTk real):** `_restore_saved_geometry()` chamava `self.minsize()` na forma getter. O `customtkinter` sobrescreve `minsize()` como **setter-only** (`ctk_tk.py:182-188`: sem argumentos grava `None` em `_min_width` e compara `int < None`). Os testes unitários usavam um fake que imitava o Tk puro (getter) e mascararam o bug — falha minha de modelagem do fake.
- **Correção:** o método usa os mínimos como constantes locais (`width < 340 or height < 480`, sincronizadas com `self.minsize(340, 480)` do `__init__`), sem chamar `minsize()` nunca.
- **Regressão:** o `FakeApp` do teste agora **levanta TypeError se `minsize()` for chamado sem argumentos** (replica a semântica CTk), além de teste E2E com janela CTk real no display confirmando que a posição chega ao WM.
- **Footage no GNOME (verificado após a correção):** probe com bus D-Bus real simulando o Shell provou 11 capturas consecutivas em ritmo de footage (`FOOTAGE_FPS=3`) todas com `flash=false`, e o caminho do `image_matcher` usa o mesmo backend — footage e detecção de imagem funcionam por frame no GNOME.

---
- **Limitação honesta:** não há sessão GNOME nesta máquina (Fedora 45 KDE), pelo que o comportamento sem flash, a extensão ativa e o placement multi-monitor não puderam ser reproduzidos ponta-a-ponta; a verificação é por contrato (D-Bus real com bus de teste, código-fonte upstream do Shell, testes unitários da matemática de escala/geomtria). O E2E com Tk real dentro do overlay não correu aqui (sem Xvfb).

---


## 1. Melhorias aplicadas ao `PyTinyTask-LINUX`

### 1.1 Redução de uso de RAM no startup (`main.py`)
- **Origem:** commit `b78b47d` (*Stop numpy reserving ~360 MB for idle BLAS threads*).
- **Alteração:** definição de `os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")` antes de qualquer importação de `numpy` ou `cv2`.
- **Motivo:** o OpenBLAS aloca buffers de trabalho por thread de CPU ao carregar o `numpy` (~360 MB de commit em CPUs de 12 threads). Como o PyTinyTask não faz álgebra linear pesada (o OpenCV usa suas próprias threads para template matching), 1 thread BLAS é suficiente.

### 1.2 Log de falhas fatais (`main.py`)
- **Origem:** `_enable_crash_log` em `PyTinyTask-WINDOWS/main.py`.
- **Alteração:** ativação de `faulthandler.enable(file=..., all_threads=True)` gravando em `pytinytask-crash.log` para capturar segfaults, aborts e `Fatal Python error` em extensões nativas (C/Rust/OpenCV/Tk).

### 1.3 Correção de crash no painel de propriedades (`editors/vmm_properties.py`)
- **Origem:** commit `611c357` (*Fix the Vision IF selection panel crashing in the editor*).
- **Alteração:** os helpers `tracked_entry_edit` e `tracked_command` foram movidos para antes do bloco `MULTI-SELECTION MODE`, evitando `UnboundLocalError` ao selecionar um `vision_if` junto com suas ações filhas.
- **Teste adicionado:** `tests/test_vmm_properties_panel.py`.

### 1.4 Otimização de busca multi-escala no Vision Engine (`core/vision_engine.py`)
- **Origem:** commit `97bfbbf` (*Make picked image clicks faster*).
- **Alteração:**
  - Adicionado `CLEAR_MATCH = 0.95` e cache `self._good_sizes` (limpo também em `clear_template_cache()`).
  - Quando `scale_steps > 1`, as escalas candidatas são ordenadas pela proximidade com a última escala que encontrou o template, e o loop encerra antecipadamente (`break`) quando há um match claro (`>= max(confidence, CLEAR_MATCH)`) ou quando a escala lembrada continua dando match.
- **Impacto:** evita re-executar `cv2.matchTemplate` para todas as escalas quando o alvo mantém o mesmo tamanho na tela.

---

## 2. O que NÃO foi portado (intencionalmente)

Para manter o `PyTinyTask-LINUX` limpo, estável e focado em Linux/Wayland, foram excluídas:
- **Subsistema Windows e sessão secundária RDP:** `winio/`, `background/`, `PyInstaller` (`.spec`/`.ps1`), `ucrtbase` crash redirection.
- **Automação específica de jogos/Roblox:** `core/coord_frame.py`, `core/triggers.py`, `core/trigger_aim.py`, `core/trigger_keep.py`, `core/player_triggers.py`, `core/roblox_launch.py`, `core/reconnect.py`, `core/alerts.py`, `editors/trigger_picker.py`.

---

## 3. Notas de Arquitetura: Rust vs Python no estado atual

- **Já em Rust (`native/src/lib.rs`):**
  - `pytinytask_render_paths`: rasterização de segmentos de caminho no canvas.
  - `pytinytask_build_cursor_index`: indexação/busca temporal de posição do cursor.
- **Já em C (`linuxio/native/wayland-input.c`):** injeção de teclado/ponteiro virtual Wayland.
- **Onde Python já é adequado:** UI Tkinter/editor, orquestração de alto nível e chamadas ao OpenCV (`cv2` já executa em C++ nativo).
- **Candidatos futuros para Rust (quando houver necessidade de precisão/latência ainda maior):**
  - Loop quente de captura/gravação de eventos (`evdev`) e scheduler de playback de alta precisão (reduzindo jitter de GIL e overhead de alocação por evento).
