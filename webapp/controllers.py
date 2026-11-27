"""
Motor Unificado de Protocolos e Comunicação para TC420 e TC421
Suporta:
- TC420 via USB (HID / PyUSB)
- TC421 via Wi-Fi (UDP Broadcast porta 5000)
- TC421 via USB (HID / PyUSB com protocolo TC421)
"""
from datetime import datetime
from struct import pack
import socket
from threading import Lock
import sys
import time
from typing import Callable, Dict, List, Optional, Tuple, Any

# Comunicação USB HID Nativa no Windows (Driverless - sem precisar de Zadig/libusb!)
try:
    from win_hid import WinHidConnection, enumerate_hid_controllers
    HAS_WIN_HID = True
except ImportError:
    HAS_WIN_HID = False

# Tentativa de importar bibliotecas USB opcionais (fallback Linux/Mac)
try:
    import usb.core
    import usb.util
    HAS_PYUSB = True
except ImportError:
    HAS_PYUSB = False

try:
    import libusb_package
    HAS_LIBUSB_PKG = True
except ImportError:
    HAS_LIBUSB_PKG = False

USB_LOCK = Lock()


# =====================================================================
# 1. GERADORES DE PACOTES DE PROTOCOLO (64 BYTES)
# =====================================================================

class TC420Protocol:
    """Gera pacotes de 64 bytes para o controlador TC420 (Protocolo PLED)."""

    @staticmethod
    def _build_packet(command: int, data: bytes = b"") -> bytes:
        assert len(data) <= 56, "Payload excede 56 bytes"
        buf = bytearray(64)
        buf[0] = 0x55
        buf[1] = 0xAA
        buf[2] = command & 0xFF
        # Big-endian ushort data length at pos 3..4
        buf[3] = (len(data) >> 8) & 0xFF
        buf[4] = len(data) & 0xFF
        buf[5:5 + len(data)] = data
        buf[62] = 0x0D
        buf[63] = 0x0A
        # Checksum: soma simples dos bytes 0..60 (& 0xFF) na posição 61
        buf[61] = sum(buf[:-3]) & 0xFF
        return bytes(buf)

    @classmethod
    def time_sync(cls, dt: Optional[datetime] = None) -> bytes:
        if dt is None:
            dt = datetime.now()
        data = pack("!HBBBBB", dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
        return cls._build_packet(0x11, data)

    @classmethod
    def mode_init(cls, name: str, step_count: int, bank: int = 0) -> bytes:
        clean_name = name.encode("ascii", errors="replace")[:8]
        if not clean_name:
            clean_name = b"Mode"
        data = pack("!BB", bank & 0xFF, step_count & 0xFF) + clean_name
        return cls._build_packet(0x12, data)

    @classmethod
    def mode_step(cls, hour: int, minute: int, channels: List[int], jump_flags: int = 0) -> bytes:
        ch = [max(0, min(100, int(c))) for c in channels[:5]]
        while len(ch) < 5:
            ch.append(0)
        data = pack("!BBBBBBBB", hour & 0xFF, minute & 0xFF, ch[0], ch[1], ch[2], ch[3], ch[4], jump_flags & 0xFF)
        return cls._build_packet(0x13, data)

    @classmethod
    def mode_steps_stop(cls) -> bytes:
        return cls._build_packet(0x01)

    @classmethod
    def mode_stop(cls) -> bytes:
        return cls._build_packet(0x02)

    @classmethod
    def clear_all_modes(cls) -> bytes:
        return cls._build_packet(0x03)

    @classmethod
    def play_init(cls, name: str = "Preview") -> bytes:
        clean_name = name.encode("ascii", errors="replace")[:8]
        data = clean_name + pack("!H", 0x007F)
        return cls._build_packet(0x15, data)

    @classmethod
    def play_set_channels(cls, channels: List[int]) -> bytes:
        ch = [max(0, min(100, int(c))) for c in channels[:5]]
        while len(ch) < 5:
            ch.append(0)
        data = pack("!BBBBBBB", 0xF5, ch[0], ch[1], ch[2], ch[3], ch[4], 0x00)
        return cls._build_packet(0x16, data)


class TC421Protocol:
    """
    Gera pacotes de 64 bytes para o controlador TC421 (TimeControl).
    Suporta tanto o formato USB quanto o formato Wi-Fi (UDP Broadcast).
    """

    @staticmethod
    def _to_wifi(usb_packet: bytearray, mac_address: str) -> bytes:
        pkt = bytearray(usb_packet)
        # No Wi-Fi, o checksum sai do byte 63 e vai para o byte 61
        pkt[61] = pkt[63]
        pkt[63] = 0
        mac_bytes = mac_address.encode("ascii", errors="replace")[:12].ljust(12, b"0")
        pkt[49:61] = mac_bytes
        return bytes(pkt)

    @staticmethod
    def search_device() -> bytes:
        buf = bytearray(64)
        buf[0] = 85    # 0x55
        buf[1] = 170   # 0xAA
        buf[2] = 23    # 0x17
        buf[5] = 3
        buf[6] = 221   # 0xDD
        buf[7] = 238   # 0xEE
        buf[8] = 255   # 0xFF
        buf[61] = 227  # 0xE3
        return bytes(buf)

    @classmethod
    def time_sync(cls, dt: Optional[datetime] = None, mac: Optional[str] = None) -> bytes:
        if dt is None:
            dt = datetime.now()
        buf = bytearray(64)
        buf[0] = 85
        buf[1] = 170
        buf[2] = 2
        buf[5] = 7
        buf[6] = (dt.year >> 8) & 0xFF
        buf[7] = dt.year & 0xFF
        buf[8] = dt.month & 0xFF
        buf[9] = dt.day & 0xFF
        buf[10] = dt.hour & 0xFF
        buf[11] = dt.minute & 0xFF
        buf[12] = dt.second & 0xFF
        buf[63] = sum(buf[:13]) & 0xFF
        return cls._to_wifi(buf, mac) if mac else bytes(buf)

    @classmethod
    def clear_all_models(cls, mac: Optional[str] = None) -> bytes:
        buf = bytearray(64)
        buf[0] = 85
        buf[1] = 170
        buf[2] = 5
        buf[3] = 254
        buf[63] = 2
        return cls._to_wifi(buf, mac) if mac else bytes(buf)

    @classmethod
    def end_transmission(cls, mac: Optional[str] = None) -> bytes:
        buf = bytearray(64)
        buf[0] = 85
        buf[1] = 170
        buf[2] = 3
        buf[3] = 8
        buf[63] = 10
        return cls._to_wifi(buf, mac) if mac else bytes(buf)

    @classmethod
    def ready_play_model(cls, model_name: str, mac: Optional[str] = None) -> bytes:
        raw_name = model_name.encode("ascii", errors="replace")
        if len(raw_name) > 8:
            raw_name = raw_name[:4]
        buf = bytearray(64)
        buf[0] = 85
        buf[1] = 170
        buf[2] = 6
        buf[3] = 1
        buf[4] = 0
        buf[5] = len(raw_name)
        buf[6] = 0
        buf[7:7 + len(raw_name)] = raw_name
        buf[63] = sum(buf[:7 + len(raw_name)]) & 0xFF
        return cls._to_wifi(buf, mac) if mac else bytes(buf)

    @classmethod
    def play_model_values(cls, channels: List[int], mac: Optional[str] = None) -> bytes:
        ch = [max(0, min(100, int(c))) for c in channels[:5]]
        while len(ch) < 5:
            ch.append(0)
        val_bytes = bytes(ch)
        buf = bytearray(64)
        buf[0] = 85
        buf[1] = 170
        buf[2] = 6
        buf[3] = 2
        buf[4] = 0
        buf[5] = len(val_bytes)
        buf[6:6 + len(val_bytes)] = val_bytes
        buf[63] = sum(buf[:6 + len(val_bytes)]) & 0xFF
        return cls._to_wifi(buf, mac) if mac else bytes(buf)

    @classmethod
    def ready_load_model(cls, model_name: str, model_index: int = 0, mac: Optional[str] = None) -> bytes:
        raw_name = model_name.encode("ascii", errors="replace")
        if len(raw_name) > 8:
            raw_name = raw_name[:4]
        buf = bytearray(64)
        buf[0] = 85
        buf[1] = 170
        buf[2] = 1
        buf[3] = 1
        buf[4] = 0
        buf[5] = len(raw_name)
        buf[6] = model_index & 0xFF
        buf[7:7 + len(raw_name)] = raw_name
        buf[63] = sum(buf[:7 + len(raw_name)]) & 0xFF
        return cls._to_wifi(buf, mac) if mac else bytes(buf)

    @classmethod
    def load_model_value(cls, step_index: int, hour: int, minute: int, channels: List[int], mac: Optional[str] = None) -> bytes:
        ch = [max(0, min(100, int(c))) for c in channels[:5]]
        while len(ch) < 5:
            ch.append(0)
        value = bytes([
            step_index & 0xFF,
            hour & 0xFF,
            minute & 0xFF,
            ch[0], ch[1], ch[2], ch[3], ch[4]
        ])
        buf = bytearray(64)
        buf[0] = 85
        buf[1] = 170
        buf[2] = 1
        buf[3] = 2
        buf[4] = 0
        buf[5] = 8
        buf[6:14] = value
        buf[63] = sum(buf[:14]) & 0xFF
        return cls._to_wifi(buf, mac) if mac else bytes(buf)


# =====================================================================
# 2. TRANSPORTE E CONTROLADORES (USB + WI-FI UDP)
# =====================================================================

class UsbConnection:
    """
    Gerencia a comunicação USB com dispositivos:
    - TC421 (VID 0x0483, PID 0x5750 - MM32F103RB USB HID)
    - TC420 (VID 0x0888, PID 0x4000 - PLED USB HID)
    No Windows, usa a API nativa Win32 HID (win_hid.py) que NÃO precisa instalar nenhum driver!
    """
    TIMEOUT_MS = 600

    def __init__(self, target_model: Optional[str] = None):
        self.target_model = target_model
        self.win_hid: Optional[WinHidConnection] = None
        self.dev = None

        if HAS_WIN_HID and sys.platform == "win32":
            self.win_hid = WinHidConnection(target_model=target_model)
            self.device_info = self.win_hid.device_info
            return

        if not HAS_PYUSB:
            raise RuntimeError("Driver USB não disponível.")

        # Fallback PyUSB (Linux / Raspberry Pi)
        candidates = [(0x0483, 0x5750, "TC421"), (0x0888, 0x4000, "TC420")]
        if target_model == "TC420":
            candidates = [(0x0888, 0x4000, "TC420"), (0x0483, 0x5750, "TC421")]

        for vid, pid, model_name in candidates:
            if HAS_LIBUSB_PKG:
                try:
                    self.dev = libusb_package.find(idVendor=vid, idProduct=pid)
                except Exception:
                    self.dev = None
            if self.dev is None:
                self.dev = usb.core.find(idVendor=vid, idProduct=pid)
            if self.dev is not None:
                self.device_info = {"model": model_name, "vid_pid": f"{vid:04X}:{pid:04X}", "description": model_name}
                break

        if self.dev is None:
            raise RuntimeError("Nenhum controlador TC420 (0888:4000) ou TC421 (0483:5750) encontrado na porta USB.")

        if sys.platform != "win32":
            try:
                if self.dev.is_kernel_driver_active(0):
                    self.dev.detach_kernel_driver(0)
            except Exception:
                pass

        cfg = self.dev[0]
        intf = cfg[(0, 0)]
        self.in_ep = intf[0]
        self.out_ep = intf[1]

    def close(self):
        if self.win_hid:
            self.win_hid.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def send_and_receive(self, packet: bytes, expect_reply: bool = True) -> Optional[bytes]:
        if self.win_hid:
            return self.win_hid.send_and_receive(packet, expect_reply=expect_reply, timeout_ms=self.TIMEOUT_MS)

        self.out_ep.write(packet, timeout=self.TIMEOUT_MS)
        if not expect_reply:
            return None
        try:
            raw = self.in_ep.read(64, timeout=self.TIMEOUT_MS)
            return bytes(raw)
        except Exception:
            return None


class WifiConnection:
    """Gerencia comunicação UDP Broadcast na porta 5000 com o TC421."""
    PORT = 5000

    def __init__(self, target_ip: str = "255.255.255.255", timeout: float = 1.2):
        self.target_ip = target_ip
        self.timeout = timeout

    def send_packet(self, packet: bytes, expect_reply: bool = True) -> Tuple[Optional[bytes], Optional[str]]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(self.timeout)

        # Tenta fazer bind na porta 5000 ou 8000 como o UdpHelper.cs faz
        bound = False
        for bind_port in (5000, 8000, 0):
            try:
                sock.bind(("", bind_port))
                bound = True
                break
            except OSError:
                continue

        try:
            sock.sendto(packet, (self.target_ip, self.PORT))
            if not expect_reply:
                return None, None

            deadline = time.time() + self.timeout
            while time.time() < deadline:
                try:
                    data, addr = sock.recvfrom(1024)
                    # Ignora o próprio pacote de broadcast que começa com 0x55 0xAA (85, 170)
                    # As respostas do TC421 começam com byte 136 (0x88) e byte 0
                    if len(data) >= 5 and data[0] == 136 and data[1] == 0:
                        return data, addr[0]
                except socket.timeout:
                    break
            return None, None
        finally:
            sock.close()


# =====================================================================
# 3. FACHADA DE ALTO NÍVEL PARA OPERAÇÕES UNIFICADAS
# =====================================================================

class UnifiedControllerManager:
    """
    Executa descoberta, sincronização de relógio, upload de perfis,
    limpeza de modos e preview em tempo real para TC420 (USB) e TC421 (Wi-Fi ou USB).
    """

    @staticmethod
    def scan_devices(wifi_ip: str = "255.255.255.255") -> Dict[str, Any]:
        result = {
            "usb": {"connected": False, "devices": [], "vid_pid": "", "message": ""},
            "wifi": {"connected": False, "mac": None, "ip": None, "message": ""}
        }

        # 1. Verifica USB (Nativo Windows HID sem driver extra ou PyUSB)
        try:
            if HAS_WIN_HID and sys.platform == "win32":
                devs = enumerate_hid_controllers()
                if devs:
                    result["usb"]["connected"] = True
                    result["usb"]["devices"] = devs
                    summary = ", ".join(f"{d['model']} ({d['vid_pid']})" for d in devs)
                    result["usb"]["vid_pid"] = devs[0]["vid_pid"]
                    result["usb"]["message"] = f"Conectado via USB HID Nativo: {summary}"
                else:
                    result["usb"]["message"] = "Nenhum controlador USB (TC420 0888:4000 ou TC421 0483:5750) plugado."
            else:
                with UsbConnection() as conn:
                    result["usb"]["connected"] = True
                    result["usb"]["vid_pid"] = conn.device_info["vid_pid"]
                    result["usb"]["message"] = f"Controlador detectado via USB ({conn.device_info['description']})"
        except Exception as e:
            result["usb"]["message"] = str(e)

        # 2. Verifica Wi-Fi TC421 via UDP Broadcast
        try:
            wifi = WifiConnection(target_ip=wifi_ip, timeout=1.0)
            resp, addr_ip = wifi.send_packet(TC421Protocol.search_device(), expect_reply=True)
            if resp and len(resp) >= 16 and resp[0] == 136 and resp[2] == 23:
                mac_str = resp[4:16].decode("ascii", errors="replace")
                result["wifi"]["connected"] = True
                result["wifi"]["mac"] = mac_str
                result["wifi"]["ip"] = addr_ip
                result["wifi"]["message"] = f"TC421 encontrado na rede ({addr_ip}) - MAC: {mac_str}"
            else:
                result["wifi"]["message"] = "Nenhum TC421 respondeu ao broadcast UDP na porta 5000."
        except Exception as e:
            result["wifi"]["message"] = f"Erro na busca Wi-Fi: {str(e)}"

        return result

    @staticmethod
    def ensure_wifi_mac(mac: Optional[str] = None, wifi_ip: str = "255.255.255.255") -> Tuple[str, str]:
        if mac and len(mac.strip()) == 12:
            return mac.strip(), wifi_ip
        wifi = WifiConnection(target_ip=wifi_ip, timeout=1.2)
        resp, addr_ip = wifi.send_packet(TC421Protocol.search_device(), expect_reply=True)
        if resp and len(resp) >= 16 and resp[0] == 136 and resp[2] == 23:
            found_mac = resp[4:16].decode("ascii", errors="replace")
            return found_mac, (addr_ip or wifi_ip)
        raise RuntimeError("TC421 não encontrado via Wi-Fi (UDP porta 5000). Para usar no cabo USB, marque a opção 'TC421 via USB'.")

    @classmethod
    def sync_time(cls, mode: str, mac: Optional[str] = None, wifi_ip: str = "255.255.255.255") -> Dict[str, Any]:
        """
        mode: 'tc420_usb' | 'tc421_wifi' | 'tc421_usb'
        """
        now = datetime.now()
        if mode == "tc420_usb":
            with USB_LOCK, UsbConnection(target_model="TC420") as usb_conn:
                pkt = TC420Protocol.time_sync(now)
                resp = usb_conn.send_and_receive(pkt, expect_reply=True)
                ok = resp is not None and len(resp) > 5 and resp[4] == 1 and resp[5] == 0
                return {"success": True, "mode": mode, "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"), "raw_ack": ok}

        elif mode == "tc421_usb":
            with USB_LOCK, UsbConnection(target_model="TC421") as usb_conn:
                pkt = TC421Protocol.time_sync(now, mac=None)
                resp = usb_conn.send_and_receive(pkt, expect_reply=True)
                ack = bool(resp and len(resp) >= 2 and resp[0] == 0x88 and resp[1] == 0x85)
                return {"success": True, "mode": mode, "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"), "ack_received": ack}

        elif mode == "tc421_wifi":
            resolved_mac, target_ip = cls.ensure_wifi_mac(mac, wifi_ip)
            wifi = WifiConnection(target_ip=wifi_ip, timeout=1.5)
            pkt = TC421Protocol.time_sync(now, mac=resolved_mac)
            resp, _ = wifi.send_packet(pkt, expect_reply=True)
            ack = bool(resp and len(resp) > 4 and resp[4] == 133)
            return {
                "success": True,
                "mode": mode,
                "mac": resolved_mac,
                "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
                "ack_received": ack
            }
        else:
            raise ValueError(f"Modo desconhecido: {mode}")

    @classmethod
    def clear_modes(cls, mode: str, mac: Optional[str] = None, wifi_ip: str = "255.255.255.255") -> Dict[str, Any]:
        if mode == "tc420_usb":
            with USB_LOCK, UsbConnection(target_model="TC420") as usb_conn:
                usb_conn.send_and_receive(TC420Protocol.clear_all_modes(), expect_reply=True)
                return {"success": True, "mode": mode, "message": "Todos os modos do TC420 foram apagados via USB."}

        elif mode == "tc421_usb":
            with USB_LOCK, UsbConnection(target_model="TC421") as usb_conn:
                resp = usb_conn.send_and_receive(TC421Protocol.clear_all_models(mac=None), expect_reply=True)
                return {"success": True, "mode": mode, "message": "Todos os modos do TC421 foram apagados via USB."}

        elif mode == "tc421_wifi":
            resolved_mac, _ = cls.ensure_wifi_mac(mac, wifi_ip)
            wifi = WifiConnection(target_ip=wifi_ip, timeout=1.5)
            resp, _ = wifi.send_packet(TC421Protocol.clear_all_models(mac=resolved_mac), expect_reply=True)
            ack = bool(resp and len(resp) > 4 and resp[4] == 130)
            return {"success": True, "mode": mode, "mac": resolved_mac, "ack_received": ack, "message": "Comando de limpeza enviado ao TC421 via Wi-Fi."}

        else:
            raise ValueError(f"Modo desconhecido: {mode}")

    @classmethod
    def live_preview(cls, mode: str, channels: List[int], mac: Optional[str] = None, wifi_ip: str = "255.255.255.255") -> Dict[str, Any]:
        """Envia valores imediatos dos 5 canais (0..100) em modo Play."""
        if mode == "tc420_usb":
            with USB_LOCK, UsbConnection(target_model="TC420") as usb_conn:
                usb_conn.send_and_receive(TC420Protocol.play_init("Preview"), expect_reply=True)
                usb_conn.send_and_receive(TC420Protocol.play_set_channels(channels), expect_reply=True)
                return {"success": True, "mode": mode, "channels": channels}

        elif mode == "tc421_usb":
            with USB_LOCK, UsbConnection(target_model="TC421") as usb_conn:
                usb_conn.send_and_receive(TC421Protocol.ready_play_model("Preview", mac=None), expect_reply=False)
                time.sleep(0.06)
                usb_conn.send_and_receive(TC421Protocol.play_model_values(channels, mac=None), expect_reply=False)
                return {"success": True, "mode": mode, "channels": channels}

        elif mode == "tc421_wifi":
            resolved_mac, _ = cls.ensure_wifi_mac(mac, wifi_ip)
            wifi = WifiConnection(target_ip=wifi_ip, timeout=0.8)
            wifi.send_packet(TC421Protocol.ready_play_model("Preview", mac=resolved_mac), expect_reply=False)
            time.sleep(0.08)
            wifi.send_packet(TC421Protocol.play_model_values(channels, mac=resolved_mac), expect_reply=False)
            return {"success": True, "mode": mode, "mac": resolved_mac, "channels": channels}

        else:
            raise ValueError(f"Modo desconhecido: {mode}")

    @classmethod
    def stop_preview(cls, mode: str, mac: Optional[str] = None, wifi_ip: str = "255.255.255.255") -> Dict[str, Any]:
        if mode == "tc420_usb":
            with USB_LOCK, UsbConnection(target_model="TC420") as usb_conn:
                usb_conn.send_and_receive(TC420Protocol.mode_stop(), expect_reply=True)
                return {"success": True, "mode": mode}
        elif mode == "tc421_usb":
            with USB_LOCK, UsbConnection(target_model="TC421") as usb_conn:
                usb_conn.send_and_receive(TC421Protocol.end_transmission(mac=None), expect_reply=True)
                return {"success": True, "mode": mode}
        elif mode == "tc421_wifi":
            resolved_mac, _ = cls.ensure_wifi_mac(mac, wifi_ip)
            wifi = WifiConnection(target_ip=wifi_ip, timeout=1.0)
            wifi.send_packet(TC421Protocol.end_transmission(mac=resolved_mac), expect_reply=True)
            return {"success": True, "mode": mode}
        else:
            raise ValueError(f"Modo desconhecido: {mode}")

    @staticmethod
    def compress_steps_for_tc420(steps_48: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if len(steps_48) <= 2:
            return steps_48
        return steps_48

    @classmethod
    def upload_profile(
        cls,
        mode: str,
        profile_name: str,
        steps: List[Dict[str, Any]],
        bank: int = 0,
        mac: Optional[str] = None,
        wifi_ip: str = "255.255.255.255",
        optimize_tc420: bool = False
    ) -> Dict[str, Any]:
        clean_name = (profile_name or "Normal").strip()[:8] or "Normal"

        if mode == "tc420_usb":
            with USB_LOCK, UsbConnection(target_model="TC420") as usb_conn:
                tc420_steps = steps
                if optimize_tc420 and len(steps) > 2:
                    filtered = [steps[0]]
                    for i in range(1, len(steps) - 1):
                        prev_ch = [steps[i - 1][f"ch{c}"] for c in range(1, 6)]
                        curr_ch = [steps[i][f"ch{c}"] for c in range(1, 6)]
                        next_ch = [steps[i + 1][f"ch{c}"] for c in range(1, 6)]
                        if curr_ch != prev_ch or curr_ch != next_ch:
                            filtered.append(steps[i])
                    filtered.append(steps[-1])
                    tc420_steps = filtered

                usb_conn.send_and_receive(TC420Protocol.mode_init(clean_name, len(tc420_steps), bank=bank), expect_reply=True)

                for step in tc420_steps:
                    t_parts = step["time"].split(":")
                    hr, mn = int(t_parts[0]), int(t_parts[1])
                    chs = [int(step.get(f"ch{i}", 0)) for i in range(1, 6)]
                    jump_flag = 0x1F if step.get("jump", False) else 0x00
                    usb_conn.send_and_receive(TC420Protocol.mode_step(hr, mn, chs, jump_flag), expect_reply=True)

                usb_conn.send_and_receive(TC420Protocol.mode_steps_stop(), expect_reply=False)
                time.sleep(0.05)
                usb_conn.send_and_receive(TC420Protocol.mode_stop(), expect_reply=True)

                return {
                    "success": True,
                    "mode": mode,
                    "profile_name": clean_name,
                    "bank": bank,
                    "steps_sent": len(tc420_steps),
                    "message": f"Perfil '{clean_name}' enviado com sucesso ao TC420 via USB ({len(tc420_steps)} passos no banco {bank})."
                }

        elif mode in ("tc421_wifi", "tc421_usb"):
            steps_48 = cls.normalize_to_48_steps(steps)

            if mode == "tc421_usb":
                with USB_LOCK, UsbConnection(target_model="TC421") as usb_conn:
                    usb_conn.send_and_receive(TC421Protocol.ready_load_model(clean_name, bank, mac=None), expect_reply=True)
                    acks = 0
                    for idx, step in enumerate(steps_48):
                        hr = idx // 2
                        mn = 0 if idx % 2 == 0 else 30
                        chs = [int(step.get(f"ch{i}", 0)) for i in range(1, 6)]
                        pkt = TC421Protocol.load_model_value(idx, hr, mn, chs, mac=None)
                        resp = usb_conn.send_and_receive(pkt, expect_reply=True)
                        if resp and len(resp) >= 2 and resp[0] == 0x88:
                            acks += 1
                    usb_conn.send_and_receive(TC421Protocol.end_transmission(mac=None), expect_reply=True)
                    return {
                        "success": True,
                        "mode": mode,
                        "profile_name": clean_name,
                        "steps_sent": 48,
                        "acks_received": acks,
                        "message": f"Perfil '{clean_name}' (48 pontos) enviado com sucesso ao TC421 via cabo USB ({acks}/48 confirmações)."
                    }

            else:
                resolved_mac, _ = cls.ensure_wifi_mac(mac, wifi_ip)
                wifi = WifiConnection(target_ip=wifi_ip, timeout=1.0)

                # 1. Inicia carregamento do modelo (aguarda byte[4] == 128)
                init_pkt = TC421Protocol.ready_load_model(clean_name, bank, mac=resolved_mac)
                resp, _ = wifi.send_packet(init_pkt, expect_reply=True)

                # 2. Envia os 48 passos com retry (como em Main.cs WifiLoadModel)
                acks = 0
                for idx, step in enumerate(steps_48):
                    hr = idx // 2
                    mn = 0 if idx % 2 == 0 else 30
                    chs = [int(step.get(f"ch{i}", 0)) for i in range(1, 6)]
                    pkt = TC421Protocol.load_model_value(idx, hr, mn, chs, mac=resolved_mac)

                    step_ok = False
                    for attempt in range(5):
                        s_resp, _ = wifi.send_packet(pkt, expect_reply=True)
                        if s_resp and len(s_resp) > 4 and s_resp[4] == 129:
                            step_ok = True
                            acks += 1
                            break
                        time.sleep(0.05)

                # 3. Encerra transmissão
                wifi.send_packet(TC421Protocol.end_transmission(mac=resolved_mac), expect_reply=True)
                return {
                    "success": True,
                    "mode": mode,
                    "mac": resolved_mac,
                    "profile_name": clean_name,
                    "steps_sent": 48,
                    "acks_received": acks,
                    "message": f"Perfil '{clean_name}' enviado ao TC421 via Wi-Fi ({acks}/48 confirmações recebidas)."
                }

        else:
            raise ValueError(f"Modo desconhecido: {mode}")

    @classmethod
    def upload_multiple_profiles(
        cls,
        mode: str,
        banks_list: List[Dict[str, Any]],
        mac: Optional[str] = None,
        wifi_ip: str = "255.255.255.255",
        optimize_tc420: bool = False
    ) -> Dict[str, Any]:
        """
        Envia múltiplos modos/ciclos em sequência para os bancos 0, 1, 2... do controlador
        em uma única sessão contínua (necessário para o TC420 que fecha com mode_stop no final,
        e suportado pelo TC421 com model_index = bank).
        Cada item de banks_list tem: {"bank": int, "name": str, "steps": List[Dict]}
        """
        if not banks_list:
            raise ValueError("Nenhum ciclo informado na fila de bancos.")

        logs = []

        if mode == "tc420_usb":
            with USB_LOCK, UsbConnection(target_model="TC420") as usb_conn:
                for b_item in banks_list:
                    bank = int(b_item.get("bank", 0))
                    clean_name = (b_item.get("name") or f"Modo{bank}").strip()[:8] or f"Modo{bank}"
                    steps = b_item.get("steps", [])

                    tc420_steps = steps
                    if optimize_tc420 and len(steps) > 2:
                        filtered = [steps[0]]
                        for i in range(1, len(steps) - 1):
                            prev_ch = [steps[i - 1][f"ch{c}"] for c in range(1, 6)]
                            curr_ch = [steps[i][f"ch{c}"] for c in range(1, 6)]
                            next_ch = [steps[i + 1][f"ch{c}"] for c in range(1, 6)]
                            if curr_ch != prev_ch or curr_ch != next_ch:
                                filtered.append(steps[i])
                        filtered.append(steps[-1])
                        tc420_steps = filtered

                    init_pkt = TC420Protocol.mode_init(clean_name, len(tc420_steps), bank=bank)
                    resp_init = usb_conn.send_and_receive(init_pkt, expect_reply=True)
                    logs.append(f"[TC420 USB] Banco #{bank} ('{clean_name}'): Init TX {init_pkt[:14].hex(' ').upper()} -> RX {resp_init[:8].hex(' ').upper() if resp_init else 'TIMEOUT'}")

                    acks = 0
                    for step in tc420_steps:
                        t_parts = step["time"].split(":")
                        hr, mn = int(t_parts[0]), int(t_parts[1])
                        chs = [int(step.get(f"ch{i}", 0)) for i in range(1, 6)]
                        jump_flag = 0x1F if step.get("jump", False) else 0x00
                        s_resp = usb_conn.send_and_receive(TC420Protocol.mode_step(hr, mn, chs, jump_flag), expect_reply=True)
                        if s_resp and len(s_resp) > 5 and s_resp[4] == 1 and s_resp[5] == 0:
                            acks += 1

                    usb_conn.send_and_receive(TC420Protocol.mode_steps_stop(), expect_reply=False)
                    logs.append(f"[TC420 USB] Banco #{bank} ('{clean_name}'): {acks}/{len(tc420_steps)} passos confirmados.")
                    time.sleep(0.05)

                # Só envia o ModeStop no final de TODOS os bancos!
                stop_resp = usb_conn.send_and_receive(TC420Protocol.mode_stop(), expect_reply=True)
                logs.append(f"[TC420 USB] ModeStop Final -> RX {stop_resp[:8].hex(' ').upper() if stop_resp else 'OK'}")

            return {
                "success": True,
                "mode": mode,
                "banks_sent": len(banks_list),
                "logs": logs,
                "message": f"{len(banks_list)} ciclo(s) gravados na memória do TC420 via USB."
            }

        elif mode in ("tc421_usb", "tc421_wifi"):
            total_acks = 0
            for b_item in banks_list:
                bank = int(b_item.get("bank", 0))
                clean_name = (b_item.get("name") or f"Modo{bank}").strip()[:8] or f"Modo{bank}"
                steps_48 = cls.normalize_to_48_steps(b_item.get("steps", []))

                if mode == "tc421_usb":
                    with USB_LOCK, UsbConnection(target_model="TC421") as usb_conn:
                        init_pkt = TC421Protocol.ready_load_model(clean_name, bank, mac=None)
                        resp_init = usb_conn.send_and_receive(init_pkt, expect_reply=True)
                        logs.append(f"[TC421 USB] Banco #{bank} ('{clean_name}'): ReadyLoad TX -> RX {resp_init[:8].hex(' ').upper() if resp_init else 'SEM RESPOSTA'}")

                        acks = 0
                        for idx, step in enumerate(steps_48):
                            hr = idx // 2
                            mn = 0 if idx % 2 == 0 else 30
                            chs = [int(step.get(f"ch{i}", 0)) for i in range(1, 6)]
                            pkt = TC421Protocol.load_model_value(idx, hr, mn, chs, mac=None)
                            resp = usb_conn.send_and_receive(pkt, expect_reply=True)
                            if resp and len(resp) >= 2 and resp[0] == 0x88:
                                acks += 1
                        total_acks += acks
                        end_resp = usb_conn.send_and_receive(TC421Protocol.end_transmission(mac=None), expect_reply=True)
                        logs.append(f"[TC421 USB] Banco #{bank} ('{clean_name}'): {acks}/48 passos confirmados (EndTX RX: {end_resp[:6].hex(' ').upper() if end_resp else 'OK'}).")
                        time.sleep(0.15)
                else:
                    res = cls.upload_profile(mode="tc421_wifi", profile_name=clean_name, steps=steps_48, bank=bank, mac=mac, wifi_ip=wifi_ip)
                    logs.append(f"[TC421 Wi-Fi] Banco #{bank} ('{clean_name}'): {res.get('acks_received', 0)}/48 passos confirmados.")

            return {
                "success": True,
                "mode": mode,
                "banks_sent": len(banks_list),
                "logs": logs,
                "message": f"{len(banks_list)} ciclo(s) gravados na memória do TC421 ({mode})."
            }
        else:
            raise ValueError(f"Modo desconhecido: {mode}")

    @classmethod
    def run_hardware_diagnostic(
        cls,
        mode: str,
        action: str = "ping",
        mac: Optional[str] = None,
        wifi_ip: str = "255.255.255.255"
    ) -> Dict[str, Any]:
        """
        Diagnóstico ideal para controlador com display LCD quebrado/apagado:
        - action == 'ping': Envia TimeSync e verifica o byte exato de ACK do microcontrolador.
        - action == 'Sweep': Faz um teste físico sequencial piscando Canal 1 -> Canal 2 -> Canal 3 -> Canal 4 -> Canal 5 -> Todos -> Volta ao automático,
          retornando o log hexadecimal de cada pacote enviado e recebido!
        """
        logs = []
        now_str = datetime.now().strftime("%H:%M:%S")

        if action == "ping":
            if mode == "tc421_usb":
                with USB_LOCK, UsbConnection(target_model="TC421") as usb_conn:
                    pkt = TC421Protocol.time_sync()
                    t0 = time.time()
                    resp = usb_conn.send_and_receive(pkt, expect_reply=True)
                    dt_ms = round((time.time() - t0) * 1000, 1)
                    rx_hex = resp[:12].hex(" ").upper() if resp else "NENHUMA RESPOSTA"
                    ack_ok = bool(resp and len(resp) >= 2 and resp[0] == 0x88 and resp[1] == 0x85)
                    logs.append(f"[{now_str}] TX TimeSync (64B): {pkt[:14].hex(' ').upper()} ... Checksum={pkt[63]:02X}")
                    logs.append(f"[{now_str}] RX Hardware ({dt_ms}ms): {rx_hex}")
                    logs.append(
                        f"[{now_str}] DIAGNÓSTICO: {'✅ MICROCONTROLADOR TC421 VIVO E RESPONDENDO (ACK 0x88 0x85)! Relógio interno atualizado.' if ack_ok else '⚠️ Sem confirmação padrão.'}"
                    )
                    return {"success": ack_ok, "mode": mode, "latency_ms": dt_ms, "rx_hex": rx_hex, "logs": logs}

            elif mode == "tc420_usb":
                with USB_LOCK, UsbConnection(target_model="TC420") as usb_conn:
                    pkt = TC420Protocol.time_sync()
                    t0 = time.time()
                    resp = usb_conn.send_and_receive(pkt, expect_reply=True)
                    dt_ms = round((time.time() - t0) * 1000, 1)
                    rx_hex = resp[:12].hex(" ").upper() if resp else "NENHUMA RESPOSTA"
                    ack_ok = bool(resp and len(resp) > 5 and resp[4] == 1 and resp[5] == 0)
                    logs.append(f"[{now_str}] TX TimeSync (64B): {pkt[:14].hex(' ').upper()} ... Checksum={pkt[61]:02X}")
                    logs.append(f"[{now_str}] RX Hardware ({dt_ms}ms): {rx_hex}")
                    logs.append(
                        f"[{now_str}] DIAGNÓSTICO: {'✅ MICROCONTROLADOR TC420 VIVO E RESPONDENDO (ACK 0x00)! Relógio interno atualizado.' if ack_ok else '⚠️ Sem confirmação padrão.'}"
                    )
                    return {"success": ack_ok, "mode": mode, "latency_ms": dt_ms, "rx_hex": rx_hex, "logs": logs}

            elif mode == "tc421_wifi":
                resolved_mac, ip_found = cls.ensure_wifi_mac(mac, wifi_ip)
                wifi = WifiConnection(target_ip=wifi_ip, timeout=1.5)
                pkt = TC421Protocol.time_sync(mac=resolved_mac)
                t0 = time.time()
                resp, addr = wifi.send_packet(pkt, expect_reply=True)
                dt_ms = round((time.time() - t0) * 1000, 1)
                rx_hex = resp[:16].hex(" ").upper() if resp else "NENHUMA RESPOSTA"
                ack_ok = bool(resp and len(resp) > 4 and resp[4] == 133)
                logs.append(f"[{now_str}] Wi-Fi TC421 encontrado em {ip_found} (MAC: {resolved_mac})")
                logs.append(f"[{now_str}] RX UDP ({dt_ms}ms): {rx_hex}")
                logs.append(f"[{now_str}] DIAGNÓSTICO: {'✅ TC421 WI-FI VIVO E SINCRONIZADO!' if ack_ok else '⚠️ Sem ACK 0x85'}")
                return {"success": ack_ok, "mode": mode, "latency_ms": dt_ms, "rx_hex": rx_hex, "logs": logs}

        elif action == "sweep":
            # Teste sequencial nos 5 canais para ver fisicamente as fitas/LEDs acendendo mesmo com LCD apagado
            logs.append(f"[{now_str}] Iniciando varredura física dos 5 canais de saída ({mode})...")
            sequence = [
                ("Canal 1 = 100%", [100, 0, 0, 0, 0]),
                ("Canal 2 = 100%", [0, 100, 0, 0, 0]),
                ("Canal 3 = 100%", [0, 0, 100, 0, 0]),
                ("Canal 4 = 100%", [0, 0, 0, 100, 0]),
                ("Canal 5 = 100%", [0, 0, 0, 0, 100]),
                ("Todos os Canais = 0%", [0, 0, 0, 0, 0]),
            ]
            for label, chs in sequence:
                cls.live_preview(mode=mode, channels=chs, mac=mac, wifi_ip=wifi_ip)
                logs.append(f"  -> Ativado: {label} {chs}")
                time.sleep(0.55)
            cls.stop_preview(mode=mode, mac=mac, wifi_ip=wifi_ip)
            logs.append(f"[{now_str}] ✅ Varredura concluída! Controlador devolvido ao modo automático.")
            return {"success": True, "mode": mode, "logs": logs}

        raise ValueError(f"Ação ou modo inválido: {mode} / {action}")

    @staticmethod
    def normalize_to_48_steps(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Garante que qualquer lista de passos seja convertida/interpolada
        para os 48 intervalos exatos de 30 minutos (00:00 até 23:30) exigidos pelo TC421.
        """
        if len(steps) == 48:
            return steps

        # Converte horários existentes em minutos desde 00:00
        parsed = []
        for s in steps:
            parts = s.get("time", "00:00").split(":")
            mins = int(parts[0]) * 60 + int(parts[1])
            parsed.append((mins, [int(s.get(f"ch{i}", 0)) for i in range(1, 6)]))
        parsed.sort(key=lambda x: x[0])

        if not parsed:
            return [
                {"time": f"{idx // 2:02d}:{0 if idx % 2 == 0 else 30:02d}", "ch1": 0, "ch2": 0, "ch3": 0, "ch4": 0, "ch5": 0}
                for idx in range(48)
            ]

        result = []
        for idx in range(48):
            target_min = idx * 30
            hr = idx // 2
            mn = 0 if idx % 2 == 0 else 30
            t_str = f"{hr:02d}:{mn:02d}"

            # Procura ponto exato ou interpola entre anterior e próximo
            before = [p for p in parsed if p[0] <= target_min]
            after = [p for p in parsed if p[0] >= target_min]

            if before and before[-1][0] == target_min:
                chs = before[-1][1]
            elif before and after:
                m0, c0 = before[-1]
                m1, c1 = after[0]
                ratio = (target_min - m0) / max(1, (m1 - m0))
                chs = [round(c0[i] + (c1[i] - c0[i]) * ratio) for i in range(5)]
            elif before:
                chs = before[-1][1]
            else:
                chs = after[0][1]

            result.append({
                "time": t_str,
                "ch1": chs[0],
                "ch2": chs[1],
                "ch3": chs[2],
                "ch4": chs[3],
                "ch5": chs[4],
            })
        return result
