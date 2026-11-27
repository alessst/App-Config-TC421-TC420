"""
Comunicação USB HID Nativa no Windows (Driverless - Sem precisar de Zadig ou libusb!).
Usa as DLLs nativas do Windows (setupapi.dll, hid.dll, kernel32.dll) e pywin32 para falar
diretamente com:
- TC421 USB: VID 0x0483, PID 0x5750 (Microcontrolador MM32F103RB / STM32 Custom HID)
- TC420 USB: VID 0x0888, PID 0x4000 (Microcontrolador PLED HID)
"""
import ctypes
from ctypes import wintypes
import time
from typing import Dict, List, Optional, Tuple
import win32event
import win32file
import pywintypes

# GUID e constantes da SetupAPI / HID do Windows
class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ctypes.POINTER(ctypes.c_ulong)),
    ]

class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.ULONG),
        ("VendorID", wintypes.USHORT),
        ("ProductID", wintypes.USHORT),
        ("VersionNumber", wintypes.USHORT),
    ]

class HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wintypes.USHORT),
        ("UsagePage", wintypes.USHORT),
        ("InputReportByteLength", wintypes.USHORT),
        ("OutputReportByteLength", wintypes.USHORT),
        ("FeatureReportByteLength", wintypes.USHORT),
        ("Reserved", wintypes.USHORT * 17),
        ("NumberLinkCollectionNodes", wintypes.USHORT),
        ("NumberInputButtonCaps", wintypes.USHORT),
        ("NumberInputValueCaps", wintypes.USHORT),
        ("NumberInputDataIndices", wintypes.USHORT),
        ("NumberOutputButtonCaps", wintypes.USHORT),
        ("NumberOutputValueCaps", wintypes.USHORT),
        ("NumberOutputDataIndices", wintypes.USHORT),
        ("NumberFeatureButtonCaps", wintypes.USHORT),
        ("NumberFeatureValueCaps", wintypes.USHORT),
        ("NumberFeatureDataIndices", wintypes.USHORT),
    ]

DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010

hid_dll = ctypes.windll.hid
setupapi_dll = ctypes.windll.setupapi
kernel32_dll = ctypes.windll.kernel32

setupapi_dll.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
setupapi_dll.SetupDiGetClassDevsW.restype = wintypes.HANDLE

setupapi_dll.SetupDiEnumDeviceInterfaces.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)
]
setupapi_dll.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL

setupapi_dll.SetupDiGetDeviceInterfaceDetailW.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
]
setupapi_dll.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL

setupapi_dll.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
setupapi_dll.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

# Dispositivos conhecidos:
# (VID, PID): (Modelo, Descrição)
KNOWN_DEVICES = {
    (0x0483, 0x5750): ("TC421", "TC421 TimeControl (MM32F103RB USB HID)"),
    (0x0888, 0x4000): ("TC420", "TC420 PLED (USB HID)"),
}


def enumerate_hid_controllers() -> List[Dict]:
    """Enumera todos os controladores TC420 e TC421 conectados via USB HID no Windows."""
    hid_guid = GUID()
    hid_dll.HidD_GetHidGuid(ctypes.byref(hid_guid))

    h_dev_info = setupapi_dll.SetupDiGetClassDevsW(
        ctypes.byref(hid_guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if h_dev_info == wintypes.HANDLE(-1).value:
        return []

    found = []
    try:
        idx = 0
        while True:
            iface_data = SP_DEVICE_INTERFACE_DATA()
            iface_data.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
            if not setupapi_dll.SetupDiEnumDeviceInterfaces(
                h_dev_info, None, ctypes.byref(hid_guid), idx, ctypes.byref(iface_data)
            ):
                break
            idx += 1

            required_size = wintypes.DWORD(0)
            setupapi_dll.SetupDiGetDeviceInterfaceDetailW(
                h_dev_info, ctypes.byref(iface_data), None, 0, ctypes.byref(required_size), None
            )
            if required_size.value == 0:
                continue

            buf = ctypes.create_string_buffer(required_size.value)
            # Em Windows 64-bit, cbSize de SP_DEVICE_INTERFACE_DETAIL_DATA_W é 8; em 32-bit é 6
            cb_size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0] = cb_size

            if not setupapi_dll.SetupDiGetDeviceInterfaceDetailW(
                h_dev_info, ctypes.byref(iface_data), buf, required_size, None, None
            ):
                continue

            device_path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
            low_path = device_path.lower()

            for (vid, pid), (model, desc) in KNOWN_DEVICES.items():
                vid_str = f"vid_{vid:04x}"
                pid_str = f"pid_{pid:04x}"
                if vid_str in low_path and pid_str in low_path:
                    found.append({
                        "model": model,
                        "vid": vid,
                        "pid": pid,
                        "vid_pid": f"{vid:04X}:{pid:04X}",
                        "description": desc,
                        "path": device_path,
                    })
    finally:
        setupapi_dll.SetupDiDestroyDeviceInfoList(h_dev_info)

    return found


class WinHidConnection:
    """
    Conexão direta via Windows HID driver nativo (sem precisar instalar driver algum!).
    No protocolo Windows HID, pacotes de 64 bytes são precedidos por 1 byte de Report ID (0x00),
    totalizando 65 bytes no WriteFile / ReadFile.
    """
    def __init__(self, target_model: Optional[str] = None):
        devices = enumerate_hid_controllers()
        if not devices:
            raise RuntimeError(
                "Nenhum controlador TC420 (0888:4000) ou TC421 (0483:5750) encontrado na porta USB."
            )

        selected = None
        if target_model:
            for d in devices:
                if d["model"].upper() == target_model.upper():
                    selected = d
                    break
        if selected is None:
            selected = devices[0]

        self.device_info = selected
        self.path = selected["path"]
        self.handle = None
        self.input_report_len = 65
        self.output_report_len = 65
        self._open()

    def _open(self):
        self.handle = win32file.CreateFile(
            self.path,
            win32file.GENERIC_READ | win32file.GENERIC_WRITE,
            win32file.FILE_SHARE_READ | win32file.FILE_SHARE_WRITE,
            None,
            win32file.OPEN_EXISTING,
            win32file.FILE_FLAG_OVERLAPPED,
            0
        )

        # Verifica tamanhos dos relatórios HID
        preparsed = ctypes.c_void_p()
        if hid_dll.HidD_GetPreparsedData(int(self.handle), ctypes.byref(preparsed)):
            caps = HIDP_CAPS()
            if hid_dll.HidP_GetCaps(preparsed, ctypes.byref(caps)) == 0x00110000:  # HIDP_STATUS_SUCCESS
                if caps.InputReportByteLength > 0:
                    self.input_report_len = caps.InputReportByteLength
                if caps.OutputReportByteLength > 0:
                    self.output_report_len = caps.OutputReportByteLength
            hid_dll.HidD_FreePreparsedData(preparsed)

    def close(self):
        if self.handle:
            try:
                win32file.CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def send_and_receive(self, packet_64: bytes, expect_reply: bool = True, timeout_ms: int = 800) -> Optional[bytes]:
        assert len(packet_64) == 64, "O pacote deve ter exatamente 64 bytes"

        # Prepara buffer com Report ID 0x00 na frente (65 bytes) se OutputReportByteLength == 65
        if self.output_report_len == 65:
            out_buf = b"\x00" + packet_64
        else:
            out_buf = packet_64[:self.output_report_len].ljust(self.output_report_len, b"\x00")

        # IMPORTANTE: Arma a leitura (ReadFile) ANTES do WriteFile para não perder respostas USB HID ultra-rápidas (<1ms)!
        overlapped_r = None
        read_buf = None
        if expect_reply:
            overlapped_r = pywintypes.OVERLAPPED()
            overlapped_r.hEvent = win32event.CreateEvent(None, True, False, None)
            read_buf = win32file.AllocateReadBuffer(self.input_report_len)
            try:
                win32file.ReadFile(self.handle, read_buf, overlapped_r)
            except pywintypes.error as e:
                if e.winerror != 997:  # ERROR_IO_PENDING
                    win32file.CloseHandle(overlapped_r.hEvent)
                    overlapped_r = None

        overlapped_w = pywintypes.OVERLAPPED()
        overlapped_w.hEvent = win32event.CreateEvent(None, True, False, None)
        try:
            try:
                win32file.WriteFile(self.handle, out_buf, overlapped_w)
            except pywintypes.error as e:
                if e.winerror != 997:  # ERROR_IO_PENDING
                    raise
            rc = win32event.WaitForSingleObject(overlapped_w.hEvent, timeout_ms)
            if rc != win32event.WAIT_OBJECT_0:
                win32file.CancelIo(self.handle)
                raise TimeoutError("Timeout ao escrever pacote USB HID para o controlador.")
        finally:
            win32file.CloseHandle(overlapped_w.hEvent)

        if not expect_reply or overlapped_r is None:
            return None

        try:
            rc = win32event.WaitForSingleObject(overlapped_r.hEvent, timeout_ms)
            if rc == win32event.WAIT_OBJECT_0:
                n_bytes = win32file.GetOverlappedResult(self.handle, overlapped_r, False)
                raw = bytes(read_buf[:n_bytes])
                if len(raw) == 65 and raw[0] == 0:
                    return raw[1:]
                return raw
            else:
                win32file.CancelIo(self.handle)
                return None
        finally:
            win32file.CloseHandle(overlapped_r.hEvent)
