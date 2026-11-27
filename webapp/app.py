"""
Servidor Web Flask Unificado para Controladores TC420 e TC421
Permite gerenciar perfis, visualizar curvas de iluminação,
sincronizar relógio, testar canais em tempo real (Live Preview)
e enviar programações tanto via USB (TC420 / TC421) quanto Wi-Fi (TC421).
"""
from datetime import datetime
import json
import os
from pathlib import Path
from typing import Any, Dict, List

from flask import Flask, jsonify, render_template, request, send_file

from controllers import UnifiedControllerManager, TC420Protocol, TC421Protocol

BASE_DIR = Path(__file__).resolve().parent
PROFILES_DIR = BASE_DIR / "profiles"
MEMORY_STATE_FILE = BASE_DIR / "device_memory_state.json"
LEGACY_TC421_DIR = BASE_DIR.parent / "TC421-main" / "TC421"

PROFILES_DIR.mkdir(parents=True, exist_ok=True)


def load_device_memory_state() -> Dict[str, Any]:
    if MEMORY_STATE_FILE.exists():
        try:
            return json.loads(MEMORY_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "tc421_usb": {"last_sync": None, "last_upload": None, "banks": {}},
        "tc421_wifi": {"last_sync": None, "last_upload": None, "banks": {}},
        "tc420_usb": {"last_sync": None, "last_upload": None, "banks": {}},
    }


def save_device_memory_state(state: Dict[str, Any]):
    MEMORY_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def record_device_bank_upload(mode: str, bank: int, name: str, steps: List[Dict[str, Any]], acks: int = 48):
    state = load_device_memory_state()
    if mode not in state:
        state[mode] = {"last_sync": None, "last_upload": None, "banks": {}}
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    state[mode]["last_upload"] = now_str
    state[mode]["banks"][str(bank)] = {
        "bank": bank,
        "name": name,
        "uploaded_at": now_str,
        "acks": acks,
        "steps": UnifiedControllerManager.normalize_to_48_steps(steps),
    }
    save_device_memory_state(state)


def record_device_clear(mode: str):
    state = load_device_memory_state()
    if mode not in state:
        state[mode] = {"last_sync": None, "last_upload": None, "banks": {}}
    state[mode]["banks"] = {}
    state[mode]["last_upload"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_device_memory_state(state)


def record_device_sync(mode: str, ts: str):
    state = load_device_memory_state()
    if mode not in state:
        state[mode] = {"last_sync": None, "last_upload": None, "banks": {}}
    state[mode]["last_sync"] = ts
    save_device_memory_state(state)

app = Flask(__name__, template_folder=str(BASE_DIR / "templates"), static_folder=str(BASE_DIR / "static"))
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


@app.after_request
def add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


# =====================================================================
# CONVERSORES DE PERFIL (Formato Web <-> Formato Original TimeControl JSON)
# =====================================================================

def parse_tc421_json(data: Dict[str, Any], fallback_name: str = "Perfil") -> Dict[str, Any]:
    """
    Converte tanto o formato JSON original do TC421 (ProjectItem / ModelSet / ModelValues)
    quanto o formato moderno da aplicação Web para uma estrutura padronizada de 48 pontos.
    """
    if "steps" in data and isinstance(data["steps"], list):
        return {
            "name": data.get("name", fallback_name)[:8],
            "description": data.get("description", ""),
            "channel_names": data.get("channel_names", ["Canal 1", "Canal 2", "Canal 3", "Canal 4", "Canal 5"]),
            "steps": UnifiedControllerManager.normalize_to_48_steps(data["steps"])
        }

    # Formato original TC421 (ProjectName / ModelSet -> ModelValues com 288 itens)
    project_name = data.get("ProjectName", fallback_name)
    model_set = data.get("ModelSet", {})
    raw_values = []
    if isinstance(model_set, dict) and model_set:
        first_key = next(iter(model_set))
        model_item = model_set[first_key] or {}
        project_name = model_item.get("ModelItemName", project_name)
        raw_values = model_item.get("ModelValues", [])

    steps = []
    if len(raw_values) >= 288:
        for i in range(48):
            base = i * 6
            t_str = str(raw_values[base])
            steps.append({
                "time": t_str,
                "ch1": int(raw_values[base + 1]),
                "ch2": int(raw_values[base + 2]),
                "ch3": int(raw_values[base + 3]),
                "ch4": int(raw_values[base + 4]),
                "ch5": int(raw_values[base + 5]),
            })
    else:
        steps = UnifiedControllerManager.normalize_to_48_steps([])

    return {
        "name": str(project_name)[:8],
        "description": "Importado do formato TimeControl (TC421)",
        "channel_names": ["Canal 1 (Branco)", "Canal 2 (Azul)", "Canal 3 (Vermelho)", "Canal 4 (Verde)", "Canal 5 (UV/Aux)"],
        "steps": steps
    }


def export_to_tc421_json(profile_name: str, steps: List[Dict[str, Any]], extra_meta: Dict[str, Any] = None) -> Dict[str, Any]:
    """
    Salva o perfil sendo 100% retrocompatível com o TC421 original (ModelSet/ModelValues),
    além de incluir metadados extras para a interface Web.
    """
    steps_48 = UnifiedControllerManager.normalize_to_48_steps(steps)
    model_values = []
    for s in steps_48:
        model_values.extend([
            s["time"],
            int(s.get("ch1", 0)),
            int(s.get("ch2", 0)),
            int(s.get("ch3", 0)),
            int(s.get("ch4", 0)),
            int(s.get("ch5", 0)),
        ])

    clean_name = (profile_name or "Normal").strip()[:8] or "Normal"
    payload = {
        "ProjectPath": str(PROFILES_DIR) + os.sep,
        "ProjectName": clean_name,
        "ModelSet": {
            "ModelNaam": {
                "ModelItemName": clean_name,
                "ModelValues": model_values
            }
        }
    }
    if extra_meta:
        payload["_web_meta"] = extra_meta
    return payload


def seed_default_profiles():
    """Importa os perfis existentes (profile-normal.json, profile-on.json, profile-off.json) e cria presets úteis."""
    if LEGACY_TC421_DIR.exists():
        for f in LEGACY_TC421_DIR.glob("profile-*.json"):
            target = PROFILES_DIR / f.name
            if not target.exists():
                try:
                    target.write_bytes(f.read_bytes())
                except Exception:
                    pass

    # Cria um preset de Aquário Plantado / Amanhecer-Entardecer caso não exista
    planted_file = PROFILES_DIR / "profile-aquario-plantado.json"
    if not planted_file.exists():
        key_points = [
            {"time": "00:00", "ch1": 0,   "ch2": 2,  "ch3": 0,  "ch4": 0,  "ch5": 0},
            {"time": "06:30", "ch1": 0,   "ch2": 2,  "ch3": 0,  "ch4": 0,  "ch5": 0},
            {"time": "07:30", "ch1": 25,  "ch2": 30, "ch3": 40, "ch4": 15, "ch5": 10},
            {"time": "09:00", "ch1": 75,  "ch2": 60, "ch3": 70, "ch4": 60, "ch5": 40},
            {"time": "11:30", "ch1": 100, "ch2": 85, "ch3": 90, "ch4": 85, "ch5": 70},
            {"time": "16:30", "ch1": 100, "ch2": 85, "ch3": 90, "ch4": 85, "ch5": 70},
            {"time": "18:30", "ch1": 60,  "ch2": 50, "ch3": 75, "ch4": 40, "ch5": 25},
            {"time": "20:30", "ch1": 10,  "ch2": 35, "ch3": 25, "ch4": 5,  "ch5": 5},
            {"time": "22:00", "ch1": 0,   "ch2": 8,  "ch3": 0,  "ch4": 0,  "ch5": 0},
            {"time": "23:30", "ch1": 0,   "ch2": 2,  "ch3": 0,  "ch4": 0,  "ch5": 0},
        ]
        data = export_to_tc421_json("Plantado", key_points, {"description": "Ciclo solar suave com luar azul noturno"})
        planted_file.write_text(json.dumps(data, indent=2), encoding="utf-8")


seed_default_profiles()


# =====================================================================
# ROTAS WEB E API REST
# =====================================================================

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/scan", methods=["POST"])
def api_scan():
    body = request.get_json(silent=True) or {}
    wifi_ip = body.get("wifi_ip", "255.255.255.255") or "255.255.255.255"
    status = UnifiedControllerManager.scan_devices(wifi_ip=wifi_ip)
    return jsonify(status)


@app.route("/api/profiles", methods=["GET"])
def api_list_profiles():
    profiles = []
    for f in sorted(PROFILES_DIR.glob("*.json")):
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
            parsed = parse_tc421_json(raw, fallback_name=f.stem)
            profiles.append({
                "filename": f.name,
                "name": parsed["name"],
                "description": raw.get("_web_meta", {}).get("description", parsed["description"])
            })
        except Exception:
            continue
    return jsonify({"profiles": profiles})


@app.route("/api/profiles/<filename>", methods=["GET"])
def api_get_profile(filename: str):
    safe_name = os.path.basename(filename)
    path = PROFILES_DIR / safe_name
    if not path.exists():
        return jsonify({"error": "Perfil não encontrado"}), 404
    raw = json.loads(path.read_text(encoding="utf-8"))
    parsed = parse_tc421_json(raw, fallback_name=path.stem)
    meta = raw.get("_web_meta", {})
    if "channel_names" in meta:
        parsed["channel_names"] = meta["channel_names"]
    if "description" in meta:
        parsed["description"] = meta["description"]
    parsed["filename"] = safe_name
    return jsonify(parsed)


@app.route("/api/profiles", methods=["POST"])
def api_save_profile():
    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "Custom").strip()[:8] or "Custom"
    filename = body.get("filename") or f"profile-{name.lower().replace(' ', '-')}.json"
    safe_name = os.path.basename(filename)
    if not safe_name.endswith(".json"):
        safe_name += ".json"

    steps = body.get("steps", [])
    extra_meta = {
        "description": body.get("description", "Perfil personalizado"),
        "channel_names": body.get("channel_names", ["Canal 1", "Canal 2", "Canal 3", "Canal 4", "Canal 5"])
    }
    tc421_obj = export_to_tc421_json(name, steps, extra_meta)
    target = PROFILES_DIR / safe_name
    target.write_text(json.dumps(tc421_obj, indent=2), encoding="utf-8")
    return jsonify({"success": True, "filename": safe_name, "name": name, "message": f"Perfil '{name}' salvo em {safe_name}."})


@app.route("/api/profiles/<filename>", methods=["DELETE"])
def api_delete_profile(filename: str):
    safe_name = os.path.basename(filename)
    path = PROFILES_DIR / safe_name
    if path.exists():
        path.unlink()
        return jsonify({"success": True, "message": f"Perfil {safe_name} removido."})
    return jsonify({"error": "Arquivo não encontrado"}), 404


@app.route("/api/device-memory", methods=["GET"])
def api_get_device_memory():
    return jsonify(load_device_memory_state())


@app.route("/api/sync-time", methods=["POST"])
def api_sync_time():
    body = request.get_json(silent=True) or {}
    targets = body.get("targets", ["tc420_usb"])
    mac = body.get("mac") or None
    wifi_ip = body.get("wifi_ip") or "255.255.255.255"

    results = []
    for target in targets:
        try:
            res = UnifiedControllerManager.sync_time(mode=target, mac=mac, wifi_ip=wifi_ip)
            if res.get("success"):
                record_device_sync(target, res.get("timestamp", ""))
            results.append(res)
        except Exception as e:
            results.append({"success": False, "mode": target, "error": str(e)})

    all_ok = all(r.get("success") for r in results)
    return jsonify({"success": all_ok, "results": results}), (200 if all_ok else 207)


@app.route("/api/clear-modes", methods=["POST"])
def api_clear_modes():
    body = request.get_json(silent=True) or {}
    targets = body.get("targets", ["tc420_usb"])
    mac = body.get("mac") or None
    wifi_ip = body.get("wifi_ip") or "255.255.255.255"

    results = []
    for target in targets:
        try:
            res = UnifiedControllerManager.clear_modes(mode=target, mac=mac, wifi_ip=wifi_ip)
            if res.get("success"):
                record_device_clear(target)
            results.append(res)
        except Exception as e:
            results.append({"success": False, "mode": target, "error": str(e)})

    all_ok = all(r.get("success") for r in results)
    return jsonify({"success": all_ok, "results": results}), (200 if all_ok else 207)


@app.route("/api/upload", methods=["POST"])
def api_upload():
    body = request.get_json(silent=True) or {}
    targets = body.get("targets", ["tc420_usb"])
    profile_name = body.get("name", "Normal")
    steps = body.get("steps", [])
    bank = int(body.get("bank", 0))
    mac = body.get("mac") or None
    wifi_ip = body.get("wifi_ip") or "255.255.255.255"
    optimize_tc420 = bool(body.get("optimize_tc420", False))

    results = []
    for target in targets:
        try:
            res = UnifiedControllerManager.upload_profile(
                mode=target,
                profile_name=profile_name,
                steps=steps,
                bank=bank,
                mac=mac,
                wifi_ip=wifi_ip,
                optimize_tc420=optimize_tc420
            )
            if res.get("success"):
                record_device_bank_upload(
                    mode=target,
                    bank=bank,
                    name=res.get("profile_name", profile_name),
                    steps=steps,
                    acks=res.get("acks_received", res.get("steps_sent", 48))
                )
            results.append(res)
        except Exception as e:
            results.append({"success": False, "mode": target, "error": str(e)})

    all_ok = all(r.get("success") for r in results)
    return jsonify({"success": all_ok, "results": results}), (200 if all_ok else 207)


@app.route("/api/upload-multiple", methods=["POST"])
def api_upload_multiple():
    """
    Grava vários tipos de ciclos (ex: Banco 0 = Dia Normal, Banco 1 = Nublado, Banco 2 = Manutenção, etc.)
    de uma só vez nos controladores selecionados.
    """
    body = request.get_json(silent=True) or {}
    targets = body.get("targets", ["tc421_usb"])
    banks_raw = body.get("banks", [])
    mac = body.get("mac") or None
    wifi_ip = body.get("wifi_ip") or "255.255.255.255"
    optimize_tc420 = bool(body.get("optimize_tc420", False))

    # Se um item de banco referenciar um arquivo salvo ('filename') sem 'steps', carrega os steps do arquivo
    banks_list = []
    for idx, b in enumerate(banks_raw):
        steps = b.get("steps")
        name = b.get("name")
        filename = b.get("filename")
        if (not steps) and filename:
            safe_name = os.path.basename(filename)
            path = PROFILES_DIR / safe_name
            if path.exists():
                raw = json.loads(path.read_text(encoding="utf-8"))
                parsed = parse_tc421_json(raw, fallback_name=path.stem)
                steps = parsed["steps"]
                if not name:
                    name = parsed["name"]
        banks_list.append({
            "bank": int(b.get("bank", idx)),
            "name": (name or f"Ciclo{idx}")[:8],
            "steps": steps or []
        })

    results = []
    for target in targets:
        try:
            res = UnifiedControllerManager.upload_multiple_profiles(
                mode=target,
                banks_list=banks_list,
                mac=mac,
                wifi_ip=wifi_ip,
                optimize_tc420=optimize_tc420
            )
            if res.get("success"):
                for b_item in banks_list:
                    record_device_bank_upload(
                        mode=target,
                        bank=b_item["bank"],
                        name=b_item["name"],
                        steps=b_item["steps"],
                        acks=48
                    )
            results.append(res)
        except Exception as e:
            results.append({"success": False, "mode": target, "error": str(e), "logs": [f"Erro: {str(e)}"]})

    all_ok = all(r.get("success") for r in results)
    return jsonify({"success": all_ok, "results": results}), (200 if all_ok else 207)


@app.route("/api/diagnostic", methods=["POST"])
def api_diagnostic():
    """
    Executa teste de hardware via USB ou Wi-Fi (Ping de ACK hexadecimal + Varredura de Canais 1..5),
    ideal para saber se um controlador com display LCD queimado/apagado está funcionando perfeitamente.
    """
    body = request.get_json(silent=True) or {}
    targets = body.get("targets", ["tc421_usb"])
    action = body.get("action", "ping")  # 'ping' | 'sweep'
    mac = body.get("mac") or None
    wifi_ip = body.get("wifi_ip") or "255.255.255.255"

    results = []
    for target in targets:
        try:
            res = UnifiedControllerManager.run_hardware_diagnostic(
                mode=target,
                action=action,
                mac=mac,
                wifi_ip=wifi_ip
            )
            results.append(res)
        except Exception as e:
            results.append({"success": False, "mode": target, "error": str(e), "logs": [f"Falha em {target}: {str(e)}"]})

    all_ok = all(r.get("success") for r in results)
    return jsonify({"success": all_ok, "results": results}), (200 if all_ok else 207)


@app.route("/api/preview", methods=["POST"])
def api_preview():
    body = request.get_json(silent=True) or {}
    targets = body.get("targets", ["tc420_usb"])
    channels = body.get("channels", [0, 0, 0, 0, 0])
    mac = body.get("mac") or None
    wifi_ip = body.get("wifi_ip") or "255.255.255.255"
    stop = bool(body.get("stop", False))

    results = []
    for target in targets:
        try:
            if stop:
                res = UnifiedControllerManager.stop_preview(mode=target, mac=mac, wifi_ip=wifi_ip)
            else:
                res = UnifiedControllerManager.live_preview(mode=target, channels=channels, mac=mac, wifi_ip=wifi_ip)
            results.append(res)
        except Exception as e:
            results.append({"success": False, "mode": target, "error": str(e)})

    all_ok = all(r.get("success") for r in results)
    return jsonify({"success": all_ok, "results": results}), (200 if all_ok else 207)


@app.route("/api/inspect-packets", methods=["POST"])
def api_inspect_packets():
    """
    Simulador/Inspetor de pacotes em hexadecimal para permitir testar e visualizar
    exatamente os 64 bytes gerados para o TC420 (USB) e TC421 (USB e Wi-Fi)
    mesmo sem o hardware plugado no momento.
    """
    body = request.get_json(silent=True) or {}
    profile_name = (body.get("name") or "Normal")[:8]
    mac = (body.get("mac") or "A1B2C3D4E5F6")[:12].ljust(12, "0")
    steps = UnifiedControllerManager.normalize_to_48_steps(body.get("steps", []))
    first_step = steps[0] if steps else {"time": "00:00", "ch1": 50, "ch2": 100, "ch3": 0, "ch4": 0, "ch5": 0}
    chs = [int(first_step.get(f"ch{i}", 0)) for i in range(1, 6)]

    def to_hex(b: bytes) -> str:
        return " ".join(f"{x:02X}" for x in b)

    return jsonify({
        "tc420_usb": {
            "time_sync": to_hex(TC420Protocol.time_sync()),
            "mode_init": to_hex(TC420Protocol.mode_init(profile_name, len(steps), bank=0)),
            "first_step": to_hex(TC420Protocol.mode_step(0, 0, chs)),
            "mode_stop": to_hex(TC420Protocol.mode_stop()),
        },
        "tc421_usb": {
            "time_sync": to_hex(TC421Protocol.time_sync(mac=None)),
            "ready_load": to_hex(TC421Protocol.ready_load_model(profile_name, 0, mac=None)),
            "first_step": to_hex(TC421Protocol.load_model_value(0, 0, 0, chs, mac=None)),
            "end_tx": to_hex(TC421Protocol.end_transmission(mac=None)),
        },
        "tc421_wifi": {
            "search": to_hex(TC421Protocol.search_device()),
            "time_sync": to_hex(TC421Protocol.time_sync(mac=mac)),
            "ready_load": to_hex(TC421Protocol.ready_load_model(profile_name, 0, mac=mac)),
            "first_step": to_hex(TC421Protocol.load_model_value(0, 0, 0, chs, mac=mac)),
            "end_tx": to_hex(TC421Protocol.end_transmission(mac=mac)),
        }
    })


@app.route("/api/export-pled/<filename>", methods=["GET"])
def api_export_cli_script(filename: str):
    """Gera comando CLI equivalente para o TC420 caso o usuário queira automatizar via script."""
    safe_name = os.path.basename(filename)
    path = PROFILES_DIR / safe_name
    if not path.exists():
        return jsonify({"error": "Perfil não encontrado"}), 404
    raw = json.loads(path.read_text(encoding="utf-8"))
    parsed = parse_tc421_json(raw, fallback_name=path.stem)

    step_args = " ".join(
        f"-s {s['time']} {s['ch1']} {s['ch2']} {s['ch3']} {s['ch4']} {s['ch5']}"
        for s in parsed["steps"]
    )
    cli_cmd = f"tc420 time-sync mode -n {parsed['name']} -b 0 {step_args}"
    return jsonify({"command": cli_cmd})


if __name__ == "__main__":
    print("=" * 65)
    print("  TC420 & TC421 Unified Studio - Servidor Web Iniciado!")
    print("  Acesse no navegador: http://127.0.0.1:5050")
    print("=" * 65)
    app.run(host="0.0.0.0", port=5050, debug=True, use_reloader=True)
