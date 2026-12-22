# Plano: Ponte 2.0, iPhone e Android

Situação em 22/12/2026: PRs 1 a 3 mesclados; PR 4 implementado em `feat/distribuicao-2.0`. Base: `main` em `c8b58e8`.

## Resultado esperado

Quem conecta um Android vê o mesmo Ponte: galeria por data, baixar, importar só as fotos novas, enviar arrastando, pastas de apps, bateria e espaço. iPhone e Android podem ficar conectados ao mesmo tempo. Nada muda para quem usa iPhone.

**Decidido:** conexão por cabo via ADB, com validação em emulador e num celular real.

**Fora desta versão:** MTP, depuração sem fio (o QR code já cobre o uso sem cabo), instalar APK, espelhar a tela, backup de dados internos dos apps, macOS.

## O que cada função vira no Android

| Hoje no iPhone | No Android | Como |
|---|---|---|
| Galeria por data | Igual | Junta DCIM, Pictures, Movies e mídias do WhatsApp, também do cartão SD |
| Pastas da câmera | Igual | `DCIM` |
| Toda a mídia | **Armazenamento interno** (e **Cartão SD**, se houver) | Leitura e gravação |
| Baixar, enviar, renomear, excluir, nova pasta | Igual | Mesmo motor de transferência |
| Importar fotos novas, HEIC para JPG, miniaturas | Igual | Mesmo código; pasta padrão "Fotos do Android" |
| Arquivos de apps | Igual, com ressalva | `Android/media` (ex.: WhatsApp). `Android/data` só aparece se o aparelho permitir |
| Bateria e espaço | Igual | Consulta ao sistema |
| Wi‑Fi com QR code | Igual | Só muda o texto: "celular" e "navegador" |
| "No meu iPhone", Explorador completo | Não aparecem | O armazenamento interno já é aberto diretamente |
| Aviso de fotos só no iCloud | Não aparece | Exclusivo da Apple |
| "Confiar neste computador" | "Permitir depuração USB" | Com guia passo a passo |

## Arquitetura

```
MainWindow / CLI
      │  DeviceManager (contrato atual)
CombinedDeviceManager        novo: junta os dois e encaminha pelo id do aparelho
   ├── IOSDeviceManager      como está
   └── AndroidDeviceManager  novo: backend_android.py
             └── AdbClient   novo: adb.py (socket local para o servidor ADB)
```

`TransferEngine`, `PhotoImporter`, `ThumbnailService` e a fila falam só com `DeviceSession`, então servem para o Android quase sem mudança.

### Decisões e motivos

1. **Cliente ADB próprio e pequeno, sem `adbutils`.** A biblioteca usa a versão 1 do protocolo, com tamanho em 32 bits. Um vídeo acima de 4 GB apareceria com tamanho errado, e a conferência do Ponte o recusaria. O cliente usa `STA2`/`LIS2` (64 bits).
2. **Mínimo: Android 8.** Se o aparelho não tiver `LIS2`, lista com `LIST` e confirma cada item com `STA2`. As versões exatas de cada recurso serão conferidas pela lista de recursos do próprio aparelho.
3. **Caminhos reais** (`/storage/emulated/0/DCIM`), não uma raiz fictícia. Assim o cartão SD entra na galeria e o histórico de importação não confunde os dois volumes. A sessão informa `root_path` e `media_roots`; "Pasta acima" e a trilha param em `root_path`.
4. **Falha de um lado não derruba o outro.** Hoje, a falta do componente da Apple troca a tela inteira por um erro. Quem só tem Android não pode ver isso. O gerenciador combinado guarda o problema de cada plataforma e mantém o último aparelho conhecido durante falhas momentâneas.
5. **As duas buscas rodam em paralelo.** Sem o serviço da Apple, a recusa da conexão levou 2,07 s neste PC, quase o intervalo inteiro entre buscas (2,5 s).
6. **Convivência com outros programas.** Se já houver um servidor ADB, o Ponte usa esse. Só inicia o próprio se não houver, e só encerra o que ele mesmo iniciou.
7. **Refatoração limitada ao que o Android exige.** `main_window.py` tem 2 mil linhas; saem dele os locais e textos por plataforma. Reescrever o resto junto aumentaria o risco para quem usa iPhone.

## Etapas

Uma etapa por PR, nesta ordem. Cada PR deixa o programa funcionando.

### PR 1: preparar o núcleo (sem mudança visível)

- `core/models.py`: `DeviceInfo` ganha `platform`; `ios_version` vira `os_version`. Ajustar `cli.py`, `widgets.py`, `main_window.py`, `backend_ios.py`, `backend_mock.py` e testes.
- `core/backend.py`: `DeviceSession` ganha `root_path` e `media_roots`; novo `CombinedDeviceManager`; `get_manager()` passa a usá-lo.
- `core/gallery.py` e `core/importer.py`: usar `media_roots` da sessão. Hoje a lista de pastas está repetida nos dois.
- `gui/places.py` (novo): locais e dicas da barra lateral, tirados de `main_window.py`.
- Contagem do iCloud e backup só para iPhone.

**Pronto quando:** os testes atuais passam, e novos testes provam que a falha de um gerenciador não some com os aparelhos do outro.

### PR 2: backend Android

- `core/adb.py`: localizar o `adb` (o do instalador, depois o SDK, depois o PATH), iniciar o servidor, listar aparelhos, `shell` com código de saída e transferência de arquivos.
- `core/backend_android.py`: `AdbSession` e `AndroidDeviceManager`.
- `cli.py`: textos neutros; `devices`, `ls`, `pull`, `push` e `apps` funcionam com Android.
- `tests/fake_adb.py`: servidor ADB falso, em socket real, apoiado numa pasta temporária.

Cuidados obrigatórios, cada um com teste:

- nomes de arquivo sempre escapados antes de ir para o `shell`: um nome malicioso não pode virar comando;
- `mv` para um nome que já é pasta moveria o arquivo para dentro dela: verificar antes;
- nunca apagar a raiz de um volume;
- cancelar ou perder o cabo no meio fecha a conexão e não deixa arquivo parcial;
- arquivo acima de 4 GB com tamanho correto;
- foto enviada ou renomeada avisa o Android, para aparecer na galeria do celular (só do 8 ao 10: no 16 o sistema percebe sozinho);
- aparelho recém-ligado e nunca desbloqueado mostra "Desbloqueie o aparelho".

**Pronto quando:** os testes passam no Windows e no Linux, e baixar, enviar, substituir, renomear e excluir funcionam no emulador.

**O que o emulador mostrou (Android 9 e 16):**

- Num celular recém-instalado, a pasta `Android` pode não existir. O bloqueio é detectado pelo estado do usuário e pela existência do armazenamento, não por essa pasta.
- No Android 9, consultar o tamanho de um arquivo por vez levou 5 s para 2.000 arquivos; em lotes, 0,2 s.
- `Android/data` é legível pelo ADB no emulador com Android 16. Falta confirmar em aparelho de marca.
- No Android 9, uma foto apagada ou renomeada pelo Ponte pode continuar listada no catálogo do celular por um tempo. O Ponte não limpa esse registro porque, nessas versões, apagar o registro também apaga o arquivo.
- **Em aberto:** uma vez, em cerca de 150 idas e voltas de 20 MB, o arquivo baixado do Android 9 veio com conteúdo diferente e tamanho igual. Não se repetiu e a causa não foi encontrada. A verificação completa (SHA-256) agora compara com o hash calculado no celular e acusaria o erro; a rápida, que é a padrão, confere só o tamanho. Repetir o teste no celular real antes da 2.0.

### PR 3: interface

- Barra lateral troca os locais conforme o aparelho selecionado; ícone e versão do Android no cartão.
- Tela inicial com dois caminhos, iPhone e Android. O do Android ensina a ativar a depuração USB, sugere desligá-la depois do uso e oferece o Wi‑Fi como alternativa.
- Aparelho não autorizado: "Toque em Permitir no celular", e abre sozinho depois disso.
- Falta do componente da Apple vira aviso com botão, não mais tela de erro para todos.
- Pasta de importação separada por plataforma. Quem já tem "Recebidos do iPhone" continua usando a mesma pasta.
- Textos de `main_window.py` que mudam por plataforma vão para `gui/places.py`. Os que dizem "iPhone" em telas comuns passam a dizer "celular" ou "aparelho", inclusive na página do Wi‑Fi.
- Modo demonstração com um Android; capturas de tela atualizadas.

**Pronto quando:** os testes de interface cobrem trocar entre iPhone e Android, e o fluxo completo foi visto no emulador.

**Decidido na implementação:** ao trocar de aparelho, os arquivos do anterior saem da tela na hora. Antes, se o novo não abrisse, "Excluir" agiria no aparelho errado. Os recebidos por Wi‑Fi vão para "Recebidos do celular", ou para "Recebidos do iPhone" se essa pasta já existir.

### PR 4: distribuição e versão 2.0.0

- **Windows:** o instalador não inclui o `adb.exe`. O script `packaging/setup_android.ps1` baixa o platform-tools do Google em versão fixa, confere o SHA-256 e instala em `%LOCALAPPDATA%\Ponte\adb`. A tela inicial oferece o mesmo script quando o componente falta. Só o `adb` dessa pasta é encerrado ao atualizar ou remover.
- **Linux:** `install.sh` instala o pacote `adb`/`android-tools` e as regras USB de cada distribuição.
- README, `docs/RELEASE.md`, descrição do instalador e atalho do Linux.
- Link para o driver USB do fabricante quando o Windows não reconhecer o celular.

**Pronto quando:** o instalador foi testado num Windows sem Android SDK e a lista abaixo passou no celular real.

## Validação no celular real

Tudo dentro de uma pasta de teste criada pelo Ponte, sem tocar nos seus arquivos.

1. Primeira conexão: negar, depois permitir.
2. Galeria aberta com a biblioteca real: ordem, miniaturas e tempo de carga.
3. Baixar e enviar com verificação SHA-256, incluindo um arquivo acima de 4 GB.
4. Puxar o cabo durante um download e durante um envio.
5. Foto enviada aparece no app de galeria do celular.
6. Importar duas vezes: a segunda não copia nada.
7. iPhone e Android conectados juntos.

## Riscos

| Risco | Tratamento |
|---|---|
| Ativar a depuração USB assusta ou é bloqueado (app de banco, celular de empresa) | Guia claro, e Wi‑Fi sempre oferecido como alternativa |
| Marcas que exigem driver no Windows | Link do fabricante; o emulador não detecta esse problema, só aparelhos reais |
| `Android/data` bloqueado em versões novas: as fontes divergem | Testar no aparelho e esconder quando não houver acesso |
| Licença do `adb.exe`: os termos do SDK (3.4) proíbem redistribuir, mas a cláusula 3.5 cede à licença dos componentes abertos, e o código do `adb` é Apache 2.0 | **Decidido:** não redistribuir. O instalador baixa direto do Google, como já faz com o componente da Apple |
| Regressão para quem usa iPhone | PR 1 separado, sem mudança visível, e um teste com iPhone real antes da 2.0 |

## Fontes

- [Protocolo de arquivos do ADB](https://android.googlesource.com/platform/packages/modules/adb/+/refs/heads/android14-release/file_sync_protocol.h) e [serviços do ADB](https://android.googlesource.com/platform/packages/modules/adb/+/HEAD/docs/dev/services.md)
- [Termos do Android SDK](https://developer.android.com/studio/terms) e [licença do ADB](https://android.googlesource.com/platform/packages/modules/adb/+/HEAD/NOTICE)
- [Drivers USB por fabricante](https://developer.android.com/studio/run/oem-usb)
- [Como o scrcpy inclui o ADB](https://github.com/Genymobile/scrcpy/blob/master/app/deps/adb_windows.sh)
- [adbutils](https://github.com/openatx/adbutils)
