## Downloads

| Sistema | Arquivo | Como instalar |
|---|---|---|
| **Windows 10/11** | `Ponte-Setup-*.exe` | Dois cliques. O instalador também instala o runtime Visual C++ e os componentes da Apple (Apple Devices) e do Android (ADB, baixado do Google). |
| **Linux** (x86_64, glibc ≥ 2.35) | `ponte-linux-x86_64.tar.gz` | Extraia e rode `./install.sh`, ou use o comando de uma linha do README. |
| **Linux em outra arquitetura** (ARM, musl…) | — | `install.sh --source` (instala pelo código-fonte) |

Os arquivos `.sha256` servem para conferir se o download chegou íntegro.

> No Windows, o SmartScreen pode mostrar "Editor desconhecido", porque o instalador ainda não tem assinatura digital. Clique em **Mais informações** e depois em **Executar assim mesmo**.

## Novidades da 2.0.1

- **"No meu iPhone":** a cópia guarda no PC só os arquivos do app Arquivos, não mais o backup inteiro. A primeira leitura continua demorada, porque o iPhone envia tudo pelo cabo.
- **Android com Pasta Segura (Samsung):** a lista "Arquivos de apps" voltou a aparecer.

## Novidades da 2.0.0

- **Android pelo cabo** (Android 8 ou mais novo): galeria por data, baixar, enviar, renomear, excluir e importar só as fotos novas. Inclui armazenamento interno, cartão SD e pastas de apps, como a do WhatsApp.
- **iPhone e Android juntos:** os dois podem ficar conectados ao mesmo tempo, cada um com seus locais.
- **Tela inicial com um guia para cada aparelho.** No Android, ela ensina a ligar a depuração USB. Quem não quiser ligá-la pode usar o Wi‑Fi.
- **Só usa Android?** O Ponte não exige mais o componente da Apple.
- **Troca de aparelho mais segura:** os arquivos do aparelho anterior saem da tela na hora.
- **Galeria e importação** pulam pastas marcadas com `.nomedia`, e uma pasta que some no meio da importação não a interrompe mais.
- **Wi‑Fi:** em instalações novas, os arquivos vão para "Recebidos do celular". Quem já tem "Recebidos do iPhone" continua usando essa pasta.

## Novidades da 1.5.5

- **Cópia do app Arquivos:** o backup completo não para mais depois de 2 minutos e pode ser cancelado a qualquer momento.
- **App Arquivos pelo cabo, nos dois sentidos:** abrir as pastas dos apps voltou a funcionar, e o botão Enviar agora aparece em "No meu iPhone". O arquivo vai para a pasta de um app compatível (ex.: VLC), visível no app Arquivos.
- **Seus arquivos mais protegidos:**
  - "Apagar cópias" remove só as cópias do iPhone, nunca outros arquivos da mesma pasta;
  - ao substituir um arquivo no iPhone, o antigo só some depois que o novo está no lugar;
  - dois envios pelo Wi‑Fi com o mesmo nome não se sobrescrevem mais.
- **Wi‑Fi:** quando um envio falha, a janela avisa em vez de ficar parada em "Recebendo…".
- **Reconexão:** a lista de apps e a contagem de fotos são atualizadas quando o iPhone volta.
- **Linux:** o instalador não recusa mais sistemas compatíveis por engano.
- Menos uso de memória ao rolar a galeria, e arquivos de log com tamanho limitado.

## Novidades da 1.5.4

- Wi‑Fi: o campo do endereço mostra o começo do link.

## Novidades da 1.5.3

- Janela do Wi‑Fi: fundo escuro na área com rolagem e endereço completo num campo que dá para selecionar.

## Novidades da 1.5.2

- Janela do Wi‑Fi: o QR code não fica mais por cima das instruções em telas pequenas ou com zoom (125%/150%). O conteúdo ganhou rolagem quando falta espaço.

## Novidades da 1.5.1

- Barra lateral: nomes mais curtos (Galeria, Pastas da câmera, Toda a mídia, No meu iPhone, Explorador completo), sem texto cortado nem barra de rolagem lateral.

## Novidades da 1.5

- **Instalador próprio para Windows:** instala o Ponte, o runtime da Microsoft e o componente da Apple, cria a regra do Firewall só para redes privadas e os atalhos.
- **Wi‑Fi mais seguro:**
  - escuta só na rede escolhida;
  - trava no primeiro iPhone que abrir a página;
  - desliga sozinho após 30 minutos sem uso;
  - não tem limite de tamanho de arquivo.
- **Explorador completo (backup):** mostra o app Arquivos ("No meu iPhone"), os dados de cada app, os grupos de apps e o sistema.
- **Galeria por data de criação** (as mais recentes primeiro), com agrupamento por dia, mês ou ano e aviso de fotos que estão só no iCloud.
- Correções: a seleção na grade passou a funcionar, e a tela "Procurando aparelhos" não fica mais presa nem com o texto cortado.
