# TC420 & TC421 Unified Studio

Interface Web unificada em Python (**Flask**) para configurar, diagnosticar e controlar luminárias LED com controladores **TC420 (USB)** e **TC421 (USB e Wi-Fi)** em um só lugar — sem precisar alternar entre softwares antigos (*PLED* e *TimeControl*) e com suporte **Plug & Play no Windows** (sem necessidade de Zadig ou drivers externos).

---

## ✨ Principais Funcionalidades

- **Controle Unificado (Envio Simultâneo):** Programe e sincronize **TC421 via USB**, **TC421 via Wi-Fi** e **TC420 via USB** com a mesma curva de iluminação ao mesmo tempo.
- **Plug & Play no Windows (Sem Driver Extra):** O módulo `win_hid.py` utiliza a API nativa do Windows (`hid.dll`, `setupapi.dll` e `pywin32`) para se comunicar diretamente com o **TC421 (`VID 0483:PID 5750`)** e o **TC420 (`VID 0888:PID 4000`)**, gravando todos os 48 pontos em menos de **1 segundo** (`~0.9s`).
- **Editor Visual de Curva 24h (48 Pontos de 30 min):** Clique e arraste diretamente no gráfico em Canvas para ajustar a intensidade (`0%` a `100%`) de cada um dos 5 canais (`CH1` a `CH5`), além de contar com presets rápidos (*Ciclo Solar*, *Aquário Plantado + Luar*, *Marinho Reef*, *Tudo 100%*, *Tudo 0%*) e suavização de curva.
- **Múltiplos Ciclos (Bancos `0..63`):** Monte uma fila com vários modos/perfis diferentes (ex: Banco 0 = Dia Normal, Banco 1 = Nublado, Banco 2 = Manutenção) e grave todos em sequência na memória do aparelho.
- **Espelho da Memória & Potência em Tempo Real:** Registra os ciclos confirmados por ACK em `webapp/device_memory_state.json` e estima a porcentagem exata de cada canal (`CH1` a `CH5`) no minuto atual com interpolação linear.
- **Diagnóstico & Mini-Terminal TX/RX (Ideal para Display LCD Quebrado/Apagado):**
  - **Ping USB / Wi-Fi:** Testa a resposta hexadecimal do microcontrolador (`88 85` no TC421 / `00` no TC420) e sincroniza o relógio com latência em ms.
  - **Varredura Física (`CH1` a `CH5`):** Pisca os 5 canais sequencialmente para validar as saídas MOSFET mesmo sem enxergar o visor.
  - **Teste ao Vivo (Live Preview):** Sliders de 0% a 100% para testar cores e intensidades imediatamente sem sobrescrever a memória gravada.
- **Perfis JSON Retrocompatíveis:** Lê e exporta arquivos `.json` no formato oficial `ProjectItem / ModelSet / ModelValues` do TC421 e traduz automaticamente para os pacotes de passos do TC420.
- **Inspetor Hexadecimal:** Exibe em tempo real os pacotes binários de 64 bytes gerados para os três protocolos (`TC420 USB`, `TC421 USB` e `TC421 Wi-Fi`).

---

## 🔌 Comparativo Técnico dos Protocolos

| Recurso | TC420 (USB) | TC421 (USB) | TC421 (Wi-Fi) |
| :--- | :--- | :--- | :--- |
| **Identificação / Transporte** | USB HID (`0888:4000`) | USB HID (`0483:5750` — MM32F103RB) | UDP Broadcast Porta `5000` |
| **Tamanho do Pacote** | 64 bytes (`55 AA ...`) | 64 bytes (`55 AA ...`) | 64 bytes (`55 AA ...`) |
| **Posição do Checksum** | Byte `61` (+ `0D 0A` nos bytes `62..63`) | Byte `63` | Byte `61` (+ MAC 12 bytes em `49..60`) |
| **Estrutura da Programação** | Passos de rampa (`HH:MM` + `CH1..5` + flags) | 48 slots fixos (de 30 em 30 min, `00:00` a `23:30`) | 48 slots fixos (de 30 em 30 min, `00:00` a `23:30`) |

> [!NOTE]
> **Sobre leitura da memória do controlador:** Os firmwares originais de fábrica do TC420 e do TC421 possuem apenas comandos de **escrita (write-only)** com resposta de confirmação (**ACK**) — não há comando de download dos dados armazenados na Flash interna do chip. Por isso, o painel mantém o **Espelho da Memória** local com todos os bancos que receberam confirmação (`48/48 ACKs`).

---

## 📁 Estrutura do Repositório

```text
TC421-main/
├── Iniciar_Painel_TC420_TC421.bat   # Atalho Windows (reinicia porta 5050 e abre navegador)
├── README.md                        # Documentação do projeto
├── webapp/
│   ├── app.py                       # Servidor Web Flask + API REST + Espelho de Memória
│   ├── controllers.py               # Motor unificado de protocolos (TC420 USB, TC421 USB e Wi-Fi)
│   ├── win_hid.py                   # Driver USB HID nativo para Windows (sem Zadig/libusb)
│   ├── requirements.txt             # Dependências Python (Flask, pyusb, libusb-package)
│   ├── templates/
│   │   └── index.html               # Interface Web completa (Gráfico, Bancos, Live Preview, Terminal)
│   └── profiles/                    # Perfis JSON salvos e presets iniciais
├── tc420-main/                      # Projeto base de referência (protocolo Python TC420)
└── TC421-main/                      # Projeto base de referência (protocolo C# TC421)
```

---

## ⚙️ Requisitos e Instalação

- **Python 3.10+** (testado em Python 3.14)

### Windows
No Windows, a comunicação USB funciona de forma nativa via `pywin32` (Win32 HID), e o servidor web utiliza `Flask`:

```powershell
pip install Flask pywin32
```

*(Opcionalmente, para instalar todas as dependências listadas em `webapp/requirements.txt`, incluindo fallback `pyusb`):*

```powershell
pip install -r webapp/requirements.txt
```

### Linux / Raspberry Pi
1. Instale as dependências:
   ```bash
   pip3 install -r webapp/requirements.txt
   ```
2. Configure a permissão USB (`udev`) para acessar os controladores sem precisar de `root` (crie o arquivo `/etc/udev/rules.d/99-tc420-tc421.rules`):
   ```udev
   SUBSYSTEM=="usb", ATTRS{idVendor}=="0888", ATTRS{idProduct}=="4000", GROUP="plugdev", MODE="0664"
   SUBSYSTEM=="usb", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5750", GROUP="plugdev", MODE="0664"
   ```
   Em seguida, recarregue as regras e adicione seu usuário ao grupo `plugdev`:
   ```bash
   sudo udevadm control --reload-rules
   sudo usermod -aG plugdev $USER
   ```

---

## 🚀 Como Executar

### Windows (Modo Rápido)
Dê um duplo clique em **`Iniciar_Painel_TC420_TC421.bat`** na raiz do projeto. Ele encerra eventuais instâncias antigas na porta `5050`, inicia o servidor Flask e abre o navegador automaticamente.

### Via Terminal (Windows / Linux / macOS)
```bash
cd webapp
python app.py
```

### Acessando a Interface
- **No mesmo computador:** `http://127.0.0.1:5050`
- **Pelo celular ou tablet na mesma rede Wi-Fi:** O servidor escuta em `0.0.0.0:5050`, então basta acessar `http://<IP-DO-SEU-PC>:5050` no navegador do celular (ideal para controlar o TC421 via Wi-Fi ou dispositivos plugados no PC).

---

## 🌐 Referência Rápida da API REST

| Método & Rota | Descrição |
| :--- | :--- |
| `POST /api/scan` | Detecta controladores via USB (`0483:5750` / `0888:4000`) e via Wi-Fi UDP (`5000`) |
| `GET /api/profiles` | Lista todos os perfis `.json` salvos em `webapp/profiles/` |
| `GET /api/profiles/<filename>` | Carrega os 48 pontos de um perfil específico |
| `POST /api/profiles` | Salva um perfil no formato compatível com TC421/TimeControl |
| `DELETE /api/profiles/<filename>` | Remove um perfil salvo |
| `POST /api/upload` | Envia o perfil atual para um banco específico nos destinos selecionados |
| `POST /api/upload-multiple` | Grava múltiplos ciclos (Bancos `0, 1, 2...`) em sequência |
| `POST /api/sync-time` | Sincroniza o relógio interno dos controladores com a hora do servidor |
| `POST /api/clear-modes` | Limpa todos os modos gravados na memória do controlador |
| `POST /api/preview` | Aplica valores imediatos (`CH1..CH5`) em tempo real ou encerra o preview |
| `POST /api/diagnostic` | Executa `ping` (teste de ACK hexadecimal) ou `sweep` (varredura física `CH1..CH5`) |
| `GET /api/device-memory` | Retorna o estado do Espelho de Memória salvo localmente |
| `POST /api/inspect-packets` | Retorna os pacotes hexadecimais de 64 bytes para depuração |

---

## 📦 Dica Antes de Subir no GitHub

Crie ou atualize um arquivo `.gitignore` na raiz do repositório para não versionar arquivos temporários ou estado local da sua máquina:

```gitignore
__pycache__/
*.pyc
webapp/device_memory_state.json
.venv/
venv/
```

---

## 🙏 Créditos e Referências

Este projeto unifica e expande a engenharia reversa dos protocolos originais documentados nas pastas de referência:
- **TC420 Python Library & CLI** (`tc420-main/`) — Adam Wallner (GPLv3)
- **TC421 Reverse Engineering** (`TC421-main/`) — Implementação C# do protocolo TimeControl USB/Wi-Fi
