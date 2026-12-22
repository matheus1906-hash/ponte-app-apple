<p align="center">
  <img src="docs/img/logo.png" width="96" alt="Ponte">
</p>

<h1 align="center">Ponte</h1>

<p align="center">
  Transfira fotos, vídeos e arquivos entre <b>iPhone/iPad</b> e <b>Windows ou Linux</b>, por <b>cabo USB</b> ou <b>Wi‑Fi (QR code)</b>, sem nuvem e sem compactar.
</p>

<p align="center">
  <a href="https://github.com/matheus1906-hash/ponte-app-apple/releases/latest"><b>⬇ Baixar a versão mais recente</b></a>
  ·
  <a href="https://github.com/matheus1906-hash/ponte-app-apple/actions/workflows/ci.yml"><img src="https://github.com/matheus1906-hash/ponte-app-apple/actions/workflows/ci.yml/badge.svg" alt="Testes"></a>
</p>

<p align="center">
  <img src="docs/img/galeria.png" width="860" alt="Galeria do Ponte">
</p>

## O que ele faz

- **Galeria do iPhone** ordenada pela data em que cada foto foi criada (as mais recentes primeiro), juntando todas as pastas do rolo da câmera. Dá para agrupar por **dia, mês ou ano**.
- **Baixar** uma foto, um grupo selecionado ou tudo. As fotos novas podem ser **importadas** em pastas Ano/Mês, com conversão opcional de **HEIC para JPG**.
- **Enviar** arquivos e pastas para o iPhone, inclusive arrastando do Explorador de Arquivos.
- **App Arquivos ("No meu iPhone") e dados dos apps pelo cabo**, por meio do backup oficial do iPhone. O envio vai para a pasta de um app compatível (VLC, Documents…), que aparece em Arquivos › No meu iPhone. Funciona sem internet.
- **Wi‑Fi com QR code:** envia e recebe qualquer arquivo, incluindo os do iCloud Drive, sem cabo e sem instalar nada no iPhone, **sem limite de tamanho**.
- Pastas de **apps com "Compartilhamento de Arquivos"** (VLC, Documents, Infuse…), com leitura e gravação.
- **Bateria e espaço livre** do aparelho e aviso de fotos que estão **só no iCloud**.
- Linha de comando (`ponte-cli`) para quem prefere o terminal.

| | |
|---|---|
| <img src="docs/img/selecao-agrupado.png" alt="Agrupado por mês e seleção"> | <img src="docs/img/wifi.png" alt="Wi-Fi com QR code"> |
| Agrupar por mês e selecionar várias fotos | Wi‑Fi com QR code |
| <img src="docs/img/explorador.png" alt="Explorador completo"> | <img src="docs/img/lista.png" alt="Lista detalhada"> |
| Explorador completo (via backup) | Lista detalhada |

## Instalação

### Windows 10 e 11

1. Baixe o **`Ponte-Setup-X.Y.Z.exe`** na [página de versões](https://github.com/matheus1906-hash/ponte-app-apple/releases/latest).
2. Dê dois cliques e avance. O instalador cuida de tudo:
   - instala o Ponte e cria os atalhos na Área de Trabalho e no Menu Iniciar;
   - instala o **runtime Visual C++** da Microsoft, se faltar;
   - instala o **componente da Apple** que conversa com o iPhone (o app **Apple Devices** da Microsoft Store, ou o iTunes), sempre baixado da fonte oficial da Apple;
   - libera o recebimento por Wi‑Fi no Firewall **só em redes privadas**.
3. Conecte o iPhone, desbloqueie a tela e toque em **Confiar**.

> O SmartScreen pode mostrar "Editor desconhecido", porque o instalador ainda não tem assinatura digital. Clique em **Mais informações** e depois em **Executar assim mesmo**.

### Linux (qualquer distribuição)

Com um único comando:

```bash
curl -fsSL https://raw.githubusercontent.com/matheus1906-hash/ponte-app-apple/main/packaging/linux/install.sh | bash
```

O script:

1. detecta o gerenciador de pacotes (**apt, dnf, pacman, zypper, xbps, apk** ou **emerge**) e instala o **`usbmuxd`**, que conversa com o iPhone, e as bibliotecas gráficas do Qt;
2. baixa a versão mais recente e instala em `~/.local/opt/ponte`, sem precisar de root para o programa;
3. cria o atalho no menu de aplicativos e o comando `ponte`.

Testado em Ubuntu/Debian/Mint, Fedora, Arch/Manjaro e openSUSE. Em ARM, musl (Alpine) ou glibc antiga, o script instala automaticamente **pelo código-fonte** (com `pipx`).

<details>
<summary>Instalação manual, opções e remoção</summary>

```bash
# pacote pronto (x86_64)
tar -xzf ponte-linux-x86_64.tar.gz && cd ponte-linux-x86_64 && ./install.sh

# pelo código-fonte (qualquer arquitetura)
bash install.sh --source          # ou: pipx install git+https://github.com/matheus1906-hash/ponte-app-apple.git

# só o programa, sem mexer nos pacotes do sistema
bash install.sh --no-deps

# remover
bash install.sh --uninstall
```

Se o iPhone não aparecer, confira se o `usbmuxd` está ativo: `sudo systemctl enable --now usbmuxd`. Em várias distros ele sobe sozinho quando o cabo é conectado.
</details>

## O que o iOS permite acessar

| Local | Ler | Gravar | Como |
|---|:-:|:-:|---|
| Fotos e vídeos guardados no aparelho | ✅ | ✅ | cabo (AFC) |
| Área de mídia completa (DCIM, Downloads, PhotoData…) | ✅ | ✅ | cabo (AFC) |
| Apps com "Compartilhamento de Arquivos" | ✅ | ✅ | cabo (house_arrest) |
| "No meu iPhone" (app Arquivos) | ✅ | ✅ na pasta de um app | cabo: lê pelo backup, grava na pasta de um app compatível |
| Dados internos dos apps | ✅ | — | cabo, via backup |
| iCloud Drive e qualquer arquivo escolhido no iPhone | ✅ | ✅ | Wi‑Fi (QR code) |
| Fotos que estão **só** no iCloud ("Otimizar Armazenamento") | ❌ | — | o Ponte avisa quantas são e como trazê-las |
| Sistema de arquivos inteiro | ❌ | ❌ | só com jailbreak |

O iOS isola cada app e criptografa os dados com chaves presas ao hardware. Pelo cabo, a Apple permite sair a área de mídia, as pastas de apps com compartilhamento e o backup, e o Ponte usa os três. As ferramentas de desenvolvedor da Apple (`devicectl`) só acessam contêineres de apps do próprio desenvolvedor. O chaveiro (senhas) nunca é exibido.

## Segurança

- **Gravação atômica:** cada arquivo é gravado num temporário e só recebe o nome final depois de conferido. Se o cabo cair no meio, não fica arquivo pela metade.
- **Verificação:** o tamanho é sempre conferido, e há o modo SHA‑256 opcional.
- **Nomes seguros:** nomes vindos do aparelho são sanitizados, o que bloqueia *path traversal* e nomes proibidos no Windows, e links simbólicos são ignorados.
- **Wi‑Fi:**
  - link com token aleatório de 128 bits;
  - escuta só na rede escolhida;
  - trava no primeiro aparelho que abrir a página;
  - desliga após 30 minutos sem uso;
  - Firewall liberado só em redes privadas.
- **Backups criptografados:** a senha é usada só na memória e nunca é gravada.
- **Privacidade:** sem nuvem, sem telemetria. O programa só conversa com o serviço local da Apple (`usbmuxd`).

## Desenvolvimento

```bash
git clone https://github.com/matheus1906-hash/ponte-app-apple.git && cd ponte-app-apple
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt && pip install -e .

ponte --demo          # interface com aparelhos simulados (não precisa de iPhone)
python -m pytest      # 120+ testes: núcleo, backend iOS simulado, CLI e interface
```

- **Gerar o instalador do Windows localmente:** dê dois cliques em `GERAR_PONTE_EXE.bat`.
- **Publicar uma versão:** atualize `__version__` em `src/ponte/__init__.py` e as notas em `docs/RELEASE.md`, e faça um commit no `main` com **`[release]`** na mensagem (ou crie uma tag `vX.Y.Z`). O GitHub Actions roda os testes no Windows e no Linux, gera o instalador, o pacote do Linux e as capturas de tela, e publica a Release.

```
src/ponte/
├── core/            # sem interface; 100% testável
│   ├── backend_ios.py     # pymobiledevice3: usbmux, lockdown, AFC, house_arrest, mobilebackup2
│   ├── backup_files.py    # leitor do backup (Manifest.db), app Arquivos e explorador completo
│   ├── gallery.py         # galeria unificada, agrupamento por data, contagem da Fototeca
│   ├── transfer.py        # cópia atômica, pipeline USB/disco, verificação, conflitos
│   ├── wifi_share.py      # servidor do QR code
│   └── importer.py · convert.py · thumbs.py · paths.py
├── gui/             # PySide6 (Qt 6)
└── cli.py
```

## Licença e créditos

[MIT](LICENSE) · Desenvolvido por **Matheus Medeiros Barros** · [github.com/matheus1906-hash](https://github.com/matheus1906-hash)

Construído sobre o [pymobiledevice3](https://github.com/doronz88/pymobiledevice3), o [PySide6](https://doc.qt.io/qtforpython-6/) e o [Inno Setup](https://jrsoftware.org/isinfo.php). Apple, iPhone e iPad são marcas da Apple Inc. Este projeto não tem relação com a Apple.
