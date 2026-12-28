from flask import Flask, request
import os
import json
import urllib.request
import urllib.error
import time
import re
import threading
import unicodedata

try:
    import edge_tts  # voz gratis (Microsoft Edge), sin llave
except Exception:  # si no esta instalado, el bot contesta por escrito
    edge_tts = None

try:
    import psycopg2
except Exception:  # si no esta instalado, el bot sigue funcionando sin memoria
    psycopg2 = None

try:
    import salon  # demo "salon de belleza" (Valeria)
    salon.atender_demo, salon.en_demo, salon.NO_ESCUCHE  # revisa que este completo
except Exception as e:  # si salon.py falla o no esta, el bot sigue igual que siempre
    print("Salon: no se pudo cargar salon.py:", e, flush=True)
    salon = None

app = Flask(__name__)

# Token de verificacion del webhook (el mismo que ya esta en Meta, NO cambiar)
VERIFY_TOKEN = "TuVozDigital2026Token"

# Datos secretos guardados en Render (Environment)
ACCESS_TOKEN = (
    os.environ.get("WHATSAPP_TOKEN")
    or os.environ.get("ACCESS_TOKEN")
    or os.environ.get("TOKEN")
)
PHONE_NUMBER_ID = os.environ.get("PHONE_NUMBER_ID")
# Numero de Jaime que recibe los avisos (se guarda en Render, sin + ni espacios)
ADMIN_NUMBER = (os.environ.get("ADMIN_NUMBER") or "").replace("+", "").replace(" ", "").strip()
GRAPH_URL = "https://graph.facebook.com/v23.0"

# Llave para convertir audios a texto (Groq, plan gratis). Se guarda en Render.
# Si no esta puesta, el bot sigue igual y a los audios les contesta NO_TE_ESCUCHE.
GROQ_API_KEY = (os.environ.get("GROQ_API_KEY") or "").strip()
GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_MODELO = os.environ.get("GROQ_MODELO", "whisper-large-v3-turbo")

# Groq (por Cloudflare) y los audios de Meta rechazan conexiones sin "User-Agent".
# Por eso cada pedido de audio lleva este nombre de navegador.
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 TuVozDigitalBot/1.0"

# Voz para contestar audios (se puede cambiar en Render con la variable VOZ)
VOZ = os.environ.get("VOZ", "es-GT-MartaNeural")       # mujer, Guatemala
VOZ_RESPALDO = "es-MX-DaliaNeural"                       # por si la primera falla
VELOCIDAD_VOZ = os.environ.get("VELOCIDAD_VOZ", "-10%")  # un poco mas despacio

print(
    "Audios: GROQ_API_KEY",
    ("leída (empieza con " + GROQ_API_KEY[:4] + "..., " + str(len(GROQ_API_KEY)) + " letras)")
    if GROQ_API_KEY else "NO ENCONTRADA en Render",
    flush=True,
)

# Base de datos para recordar clientes (Neon, gratis). Se guarda en Render.
DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip()
# Horas sin escribir para considerar que el cliente "regresa"
try:
    HORAS_REGRESO = float(os.environ.get("HORAS_REGRESO", "1"))
except ValueError:
    HORAS_REGRESO = 1.0

# Estado de cada cliente mientras el servidor esta encendido
# "esperando" = pidio asesor y esperamos sus datos
# "con_asesor" = ya mando sus datos; lo que escriba se reenvia a Jaime
estado_clientes = {}

# Ultima vez que Jaime le escribio al bot desde el Samsung (abre la ventana de 24 h)
ultimo_mensaje_admin = 0
VENTANA_SEGUNDOS = 23 * 60 * 60  # 23 horas, con margen de seguridad

SALUDOS = {"hola", "menu", "menú", "inicio", "buenas", "buenos dias", "buenos días",
           "buenas tardes", "buenas noches", "hi", "hello", "0"}


# ---------- Textos del bot ----------

MENU = (
    "¡Hola! 👋 Bienvenido a *TuVozDigital*.\n\n"
    "Ayudamos a negocios de Guatemala a atender a sus clientes "
    "por WhatsApp las 24 horas con un asistente automático.\n\n"
    "Escribe el número de la opción:\n"
    "1️⃣ ¿Qué hace un Agente de IA por mi negocio?\n"
    "2️⃣ Planes y precios\n"
    "3️⃣ Hablar con un asesor"
)

OPCION_1 = (
    "🤖 Un agente de WhatsApp:\n\n"
    "• Responde a tus clientes al instante, de día y de noche\n"
    "• Da precios, horarios y ubicación sin que tú estés pendiente\n"
    "• Toma pedidos y datos de contacto\n"
    "• Te pasa la conversación cuando el cliente quiere hablar con una persona\n\n"
    "Escribe *2* para ver planes o *3* para hablar con un asesor."
)

OPCION_2 = (
    "💼 Tenemos planes para negocios pequeños y medianos.\n\n"
    "Cada negocio es distinto, por eso un asesor te prepara una "
    "propuesta a tu medida.\n\n"
    "Escribe *3* y te contactamos."
)

OPCION_3 = (
    "🙌 ¡Con gusto! Un asesor de TuVozDigital te escribirá muy pronto "
    "a este mismo número.\n\n"
    "Si quieres, cuéntanos aquí el nombre de tu negocio y a qué se dedica."
)

GRACIAS_DATOS = (
    "✅ ¡Gracias! Ya le pasamos tu información al asesor. "
    "Te escribirá muy pronto.\n\n"
    "Si quieres volver al menú, escribe *menu*."
)

# Textos para cuando el cliente escribe con sus propias palabras (sin numero)
CITA = (
    "📅 ¡Con gusto te agendamos!\n\n"
    "Escríbeme tu nombre y el día y la hora que te quedan mejor, "
    "y te confirmamos muy pronto."
)

URGENCIA = (
    "😟 Lamentamos mucho la molestia. Podemos darte una cita *hoy mismo*.\n\n"
    "Escríbeme tu nombre y a qué hora puedes venir, y te confirmamos de una vez."
)

UBICACION = (
    "📍 Estamos en el Km 25 Carretera a El Salvador, Villa Canales, Guatemala.\n\n"
    "Si quieres agendar una cita, escribe *cita*."
)

NO_TE_ESCUCHE = "No te escuché bien, ¿me lo puedes escribir por favor?"

GRACIAS_CITA = (
    "✅ ¡Listo! Ya pasamos tu solicitud de cita. "
    "Te confirmamos muy pronto por aquí mismo."
)


# ---------- Enviar mensajes a WhatsApp ----------

def llamar_api(datos):
    """Envia un mensaje a Meta. Devuelve True si salio bien."""
    url = f"{GRAPH_URL}/{PHONE_NUMBER_ID}/messages"
    req = urllib.request.Request(
        url,
        data=json.dumps(datos).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print("Mensaje enviado a", datos.get("to"), "- estado", r.status, flush=True)
            return True
    except urllib.error.HTTPError as e:
        print("Error al enviar:", e.code, e.read().decode(), flush=True)
    except Exception as e:
        print("Error al enviar:", e, flush=True)
    return False


def enviar_mensaje(numero, texto):
    return llamar_api({
        "messaging_product": "whatsapp",
        "to": numero,
        "type": "text",
        "text": {"body": texto},
    })


def enviar_plantilla(numero, nombre, parametros):
    """Plan B para avisar a Jaime cuando pasaron mas de 24 horas.
    Solo funciona cuando la plantilla exista y este aprobada en Meta."""
    limpios = [" ".join(str(p).split())[:900] for p in parametros]
    return llamar_api({
        "messaging_product": "whatsapp",
        "to": numero,
        "type": "template",
        "template": {
            "name": nombre,
            "language": {"code": "es"},
            "components": [{
                "type": "body",
                "parameters": [{"type": "text", "text": p} for p in limpios],
            }],
        },
    })


def ventana_admin_abierta():
    """True si Jaime le escribio al bot hace menos de 23 horas."""
    return ultimo_mensaje_admin and (time.time() - ultimo_mensaje_admin) < VENTANA_SEGUNDOS


def avisar_admin(texto_aviso, numero_cliente, detalle):
    if not ADMIN_NUMBER:
        print("AVISO (sin ADMIN_NUMBER configurado):", texto_aviso, flush=True)
        return
    if ventana_admin_abierta():
        # Ventana abierta: aviso normal con link y todo
        if enviar_mensaje(ADMIN_NUMBER, texto_aviso):
            return
    # Ventana cerrada (o no sabemos): usar la plantilla aprobada por Meta
    print("Usando plantilla aviso_asesor", flush=True)
    if not enviar_plantilla(ADMIN_NUMBER, "aviso_asesor", ["+" + numero_cliente, detalle]):
        enviar_mensaje(ADMIN_NUMBER, texto_aviso)


# ---------- Audios: descargar y convertir a texto ----------

def descargar_audio(media_id):
    """Baja el audio de WhatsApp. Devuelve (bytes, tipo) o (None, None)."""
    try:
        # Paso 1: pedirle a Meta la direccion del audio
        req = urllib.request.Request(
            f"{GRAPH_URL}/{media_id}",
            headers={"Authorization": f"Bearer {ACCESS_TOKEN}", "User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            info = json.loads(r.read().decode("utf-8"))
        url = info.get("url")
        tipo = (info.get("mime_type") or "audio/ogg").split(";")[0].strip()
        if not url:
            print("Audio: Meta no dio la dirección del audio:", info, flush=True)
            return None, None
        # Paso 2: bajar el audio (tambien pide el token)
        req = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {ACCESS_TOKEN}", "User-Agent": USER_AGENT}
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            datos = r.read()
        print("Audio descargado:", len(datos), "bytes,", tipo, flush=True)
        return datos, tipo
    except urllib.error.HTTPError as e:
        print("Error al bajar audio:", e.code, e.read().decode(errors="ignore"), flush=True)
    except Exception as e:
        print("Error al bajar audio:", e, flush=True)
    return None, None


EXTENSIONES = {
    "audio/ogg": "ogg", "audio/opus": "ogg", "audio/mpeg": "mp3", "audio/mp3": "mp3",
    "audio/mp4": "m4a", "audio/m4a": "m4a", "audio/aac": "m4a", "audio/amr": "amr",
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/webm": "webm",
}

# Frases que Whisper a veces "inventa" cuando el audio esta vacio o con ruido
FRASES_FANTASMA = (
    "subtitulos", "subtítulos", "amara.org", "gracias por ver", "suscribete",
    "suscríbete", "gracias por su atencion", "gracias por su atención",
)


def transcribir_audio(datos, tipo):
    """Convierte el audio a texto con Groq (Whisper). Devuelve el texto o None."""
    if not GROQ_API_KEY:
        print("Audio recibido pero falta GROQ_API_KEY en Render", flush=True)
        return None
    ext = EXTENSIONES.get(tipo, "ogg")
    limite = "----TuVozDigital" + str(int(time.time() * 1000))
    partes = []
    for nombre, valor in (("model", GROQ_MODELO), ("language", "es"),
                          ("response_format", "json"), ("temperature", "0")):
        partes.append(
            f"--{limite}\r\nContent-Disposition: form-data; name=\"{nombre}\"\r\n\r\n{valor}\r\n"
            .encode("utf-8")
        )
    partes.append(
        f"--{limite}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"audio.{ext}\"\r\n"
        f"Content-Type: {tipo}\r\n\r\n".encode("utf-8") + datos + b"\r\n"
    )
    partes.append(f"--{limite}--\r\n".encode("utf-8"))
    req = urllib.request.Request(
        GROQ_URL,
        data=b"".join(partes),
        headers={
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": f"multipart/form-data; boundary={limite}",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            texto = (json.loads(r.read().decode("utf-8")).get("text") or "").strip()
    except urllib.error.HTTPError as e:
        print("Error al transcribir:", e.code, e.read().decode(errors="ignore"), flush=True)
        return None
    except Exception as e:
        print("Error al transcribir:", e, flush=True)
        return None
    print("Audio convertido a texto:", texto, flush=True)
    limpio = texto.lower()
    if len(re.sub(r"[^a-záéíóúñü0-9]", "", limpio)) < 2:
        print("Audio: Groq no encontró palabras (vacío o solo ruido)", flush=True)
        return None
    if any(f in limpio for f in FRASES_FANTASMA):
        print("Audio: Groq devolvió una frase de ruido, se ignora", flush=True)
        return None
    return texto


# ---------- Contestar con voz ----------

def texto_para_voz(texto):
    """Limpia el texto escrito para que suene bien hablado (sin emojis ni asteriscos)."""
    t = texto
    t = re.sub(r"([0-9])\ufe0f?\u20e3", r"\1", t)        # 1️⃣ -> 1
    t = t.replace("*", "").replace("_", "")
    t = t.replace("•", "")
    t = t.replace("TuVozDigital", "Tu Voz Digital")
    t = re.sub(r"\bKm\b", "kilómetro", t)
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\ufe0f\u200d]", "", t)  # emojis
    t = re.sub(r"\s*\n\s*", ". ", t)
    t = re.sub(r"\.\s*\.", ".", t)
    t = re.sub(r":\s*\.", ":", t)
    t = re.sub(r"([?!:])\.", r"\1", t)
    t = re.sub(r"\s+", " ", t).strip(" .")
    return t if t[-1:] in "?!" else t + "."


def generar_voz(texto):
    """Convierte el texto en audio MP3. Devuelve los bytes o None."""
    if edge_tts is None:
        print("Voz: falta edge-tts en requirements.txt", flush=True)
        return None
    hablado = texto_para_voz(texto)
    for voz in (VOZ, VOZ_RESPALDO):
        try:
            audio = b""
            for parte in edge_tts.Communicate(hablado, voz, rate=VELOCIDAD_VOZ).stream_sync():
                if parte.get("type") == "audio":
                    audio += parte["data"]
            if audio:
                print("Voz generada con", voz, "-", len(audio), "bytes", flush=True)
                return audio
        except Exception as e:
            print("Voz: error con", voz, ":", e, flush=True)
    return None


def subir_audio_whatsapp(audio):
    """Sube el MP3 a Meta. Devuelve el id del audio o None."""
    limite = "----TuVozDigitalVoz" + str(int(time.time() * 1000))
    cuerpo = (
        f"--{limite}\r\nContent-Disposition: form-data; name=\"messaging_product\"\r\n\r\nwhatsapp\r\n"
        f"--{limite}\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\naudio/mpeg\r\n"
        f"--{limite}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"respuesta.mp3\"\r\n"
        f"Content-Type: audio/mpeg\r\n\r\n"
    ).encode("utf-8") + audio + f"\r\n--{limite}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        f"{GRAPH_URL}/{PHONE_NUMBER_ID}/media",
        data=cuerpo,
        headers={
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": f"multipart/form-data; boundary={limite}",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8")).get("id")
    except urllib.error.HTTPError as e:
        print("Voz: error al subir audio a Meta:", e.code, e.read().decode(errors="ignore"), flush=True)
    except Exception as e:
        print("Voz: error al subir audio a Meta:", e, flush=True)
    return None


def responder(numero, texto, con_voz=False):
    """Manda UNA sola respuesta: audio si el cliente mando audio, si no por escrito.
    Si la voz falla en cualquier paso, manda el texto. Nunca manda las dos cosas."""
    if con_voz:
        try:
            audio = generar_voz(texto)
            media_id = subir_audio_whatsapp(audio) if audio else None
            if media_id and llamar_api({
                "messaging_product": "whatsapp",
                "to": numero,
                "type": "audio",
                "audio": {"id": media_id},
            }):
                return True
        except Exception as e:
            print("Voz: error inesperado:", e, flush=True)
        print("Voz: no se pudo, se contesta por escrito", flush=True)
    return enviar_mensaje(numero, texto)


# ---------- Memoria de clientes (base de datos) ----------
# Si la base de datos falla o no esta configurada, el bot sigue
# funcionando exactamente igual que antes, solo que sin recordar.

PALABRAS_MENU = {"menu", "menú", "inicio", "0"}  # siempre muestran el menu completo

NOMBRE_OPCION = {
    "1": "qué hace un chatbot por tu negocio",
    "2": "planes y precios",
    "3": "hablar con un asesor",
}

_tabla_lista = False


def conectar_db():
    if not DATABASE_URL or psycopg2 is None:
        return None
    return psycopg2.connect(DATABASE_URL, connect_timeout=10)


def preparar_tabla():
    """Crea la tabla de clientes la primera vez (si no existe)."""
    global _tabla_lista
    if _tabla_lista:
        return True
    conn = conectar_db()
    if conn is None:
        return False
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS clientes (
                        numero         TEXT PRIMARY KEY,
                        nombre         TEXT,
                        nombre_perfil  TEXT,
                        opcion         TEXT,
                        negocio        TEXT,
                        primer_mensaje TIMESTAMPTZ DEFAULT NOW(),
                        ultimo_mensaje TIMESTAMPTZ DEFAULT NOW()
                    )
                """)
        _tabla_lista = True
        print("Memoria de clientes lista", flush=True)
        return True
    finally:
        conn.close()


def leer_cliente(numero):
    """Devuelve lo que sabemos del cliente, o None si es nuevo."""
    try:
        if not preparar_tabla():
            return None
        conn = conectar_db()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT nombre, nombre_perfil, opcion, negocio, "
                    "EXTRACT(EPOCH FROM (NOW() - ultimo_mensaje)) "
                    "FROM clientes WHERE numero = %s",
                    (numero,),
                )
                fila = cur.fetchone()
        finally:
            conn.close()
        if not fila:
            return None
        return {
            "nombre": fila[0],
            "nombre_perfil": fila[1],
            "opcion": fila[2],
            "negocio": fila[3],
            "segundos_sin_escribir": float(fila[4] or 0),
        }
    except Exception as e:
        print("Memoria: error al leer cliente:", e, flush=True)
        return None


def guardar_cliente(numero, nombre=None, nombre_perfil=None, opcion=None, negocio=None):
    """Guarda o actualiza al cliente. Solo cambia los datos que vienen llenos."""
    try:
        if not preparar_tabla():
            return
        conn = conectar_db()
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO clientes (numero, nombre, nombre_perfil, opcion, negocio)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (numero) DO UPDATE SET
                            nombre         = COALESCE(EXCLUDED.nombre, clientes.nombre),
                            nombre_perfil  = COALESCE(EXCLUDED.nombre_perfil, clientes.nombre_perfil),
                            opcion         = COALESCE(EXCLUDED.opcion, clientes.opcion),
                            negocio        = COALESCE(EXCLUDED.negocio, clientes.negocio),
                            ultimo_mensaje = NOW()
                    """, (numero, nombre, nombre_perfil, opcion, negocio))
        finally:
            conn.close()
    except Exception as e:
        print("Memoria: error al guardar cliente:", e, flush=True)


def detectar_nombre(texto):
    """Busca el nombre si el cliente lo dice: 'me llamo Ana', 'mi nombre es Luis', 'soy Carlos'."""
    if not texto:
        return None
    m = re.search(
        r"\b(?:me llamo|mi nombre es|soy)\s+([A-Za-zÁÉÍÓÚÑÜáéíóúñü]{2,20})"
        r"(?:\s+([A-Za-zÁÉÍÓÚÑÜáéíóúñü]{2,20}))?",
        texto,
        re.IGNORECASE,
    )
    if not m:
        return None
    no_son_nombres = {
        "el", "la", "los", "las", "un", "una", "de", "del", "dueño", "dueña",
        "propietario", "propietaria", "doctor", "doctora", "dentista", "medico",
        "médico", "gerente", "encargado", "encargada", "nuevo", "nueva", "cliente",
        "yo", "muy", "bien", "interesado", "interesada", "de", "parte", "quien",
    }
    primero = m.group(1)
    if primero.lower() in no_son_nombres:
        return None
    # Con "soy" pedimos mayúscula para no confundir "soy dentista" con un nombre
    if m.group(0).lower().startswith("soy") and not primero[0].isupper():
        return None
    nombre = primero.capitalize()
    segundo = m.group(2)
    if segundo and segundo[0].isupper() and segundo.lower() not in no_son_nombres:
        nombre += " " + segundo.capitalize()
    return nombre


def es_cliente_que_regresa(cliente):
    """True si ya lo conocemos, ya habia elegido algo y paso un rato sin escribir."""
    return bool(
        cliente
        and (cliente.get("opcion") or cliente.get("negocio"))
        and cliente["segundos_sin_escribir"] >= HORAS_REGRESO * 3600
    )


def mensaje_bienvenida_regreso(cliente):
    """Saludo para un cliente que ya conocemos.
    La memoria solo sirve para saludarlo por su nombre: el menu es el mismo de siempre."""
    nombre = cliente.get("nombre")
    saludo = f"¡Hola de nuevo, {nombre}! 👋" if nombre else "¡Hola de nuevo! 👋"
    # Mismo MENU, solo cambia la primera linea del saludo
    return MENU.replace("¡Hola! 👋", saludo, 1)


# ---------- Entender palabras libres (sin numero) ----------

def normalizar(texto):
    """Minusculas, sin tildes y sin signos: '¿Dónde están?' -> 'donde estan'."""
    t = unicodedata.normalize("NFD", (texto or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"[^a-z0-9#]+", " ", t)
    return " ".join(t.split())


# El orden importa: se revisa de arriba hacia abajo y gana la primera que coincida
INTENCIONES = [
    ("urgencia", [
        r"\bduele", r"\bdolor", r"\burgen", r"\bemergencia", r"\bsangra",
        r"\bhinchad", r"\binflamad", r"\binfeccion", r"\babsceso",
        r"se me (quebro|rompio|cayo|partio)",
    ]),
    ("cita", [
        r"\bcitas?\b", r"\bagend", r"\breserv", r"\bturno\b", r"\bapartar\b",
        r"\bme pueden atender\b", r"\bpuedo ir\b",
    ]),
    # Preguntas de "que hace / que es / para que sirve": opcion 1, aunque digan "agente"
    ("info", [
        r"\bque hace", r"\bque es\b", r"\bpara que sirve", r"\bcomo funciona",
        r"\bque puede hacer", r"\bque me ofrece",
    ]),
    # Hablar con una persona: solo cuando lo pide claramente
    ("asesor", [
        r"\basesor", r"\bdoctor", r"\bdoctora\b", r"\bdr\b", r"\bdra\b",
        r"\bhablar con\b", r"\buna persona\b", r"\bhumano\b",
        r"\bllam(en|ar|eme|enme)\b", r"\bencargad", r"\batiend(a|e) alguien\b",
    ]),
    ("precios", [
        r"\bcuanto\b", r"\bcuesta", r"\bcosto", r"\bprecio", r"\bvale\b",
        r"\bcobran\b", r"\btarifa", r"\bplan(es)?\b", r"\bpaquete",
        r"\bmensualidad", r"\bcotiza", r"\bsale\b",
    ]),
    ("ubicacion", [
        r"\bdonde\b", r"\bubicad", r"\bubicacion", r"\bdireccion",
        r"\bcomo llego\b", r"\bmapa\b", r"\bwaze\b", r"\bmaps\b",
        r"\bqueda[n]?\b",
    ]),
    ("info", [
        r"\bque hace\b", r"\bchatbot", r"\bcomo funciona", r"\bque es\b",
        r"\binformacion\b", r"\binfo\b", r"\bque ofrecen\b", r"\bservicios?\b",
        r"\bagentes?\b",
    ]),
]


def detectar_intencion(texto):
    """Devuelve 'urgencia', 'cita', 'asesor', 'precios', 'ubicacion', 'info' o None."""
    t = normalizar(texto)
    if not t:
        return None
    for nombre, patrones in INTENCIONES:
        for p in patrones:
            if re.search(p, t):
                return nombre
    return None


# Que opcion se guarda en la memoria segun lo que pidio
OPCION_DE_INTENCION = {
    "info": "1",
    "precios": "2",
    "asesor": "3",
    "cita": "cita",
    "urgencia": "urgencia",
    "ubicacion": "ubicacion",
}


# ---------- No contestar dos veces el mismo mensaje ----------
# Meta a veces manda el MISMO mensaje dos veces (cuando el servidor tarda en
# contestar, por ejemplo al despertar o al leer la base de datos). Antes el bot
# contestaba las dos veces: primero con la memoria y luego con el menu.
# Ahora cada mensaje (por su id) se contesta UNA sola vez.

_ids_vistos = {}
_ids_lock = threading.Lock()
_tabla_ids_lista = False


def ya_procesado(msg_id):
    """True si este mensaje ya se contesto antes. Si es nuevo, lo marca."""
    global _tabla_ids_lista
    if not msg_id:
        return False
    ahora = time.time()
    with _ids_lock:
        # limpiar ids de mas de 1 dia
        if len(_ids_vistos) > 5000:
            for k in [k for k, v in _ids_vistos.items() if ahora - v > 86400]:
                _ids_vistos.pop(k, None)
        if msg_id in _ids_vistos:
            return True
        _ids_vistos[msg_id] = ahora
    # Tambien en la base de datos (sirve aunque el servidor se reinicie)
    try:
        conn = conectar_db()
        if conn is None:
            return False
        try:
            with conn:
                with conn.cursor() as cur:
                    if not _tabla_ids_lista:
                        cur.execute(
                            "CREATE TABLE IF NOT EXISTS mensajes_procesados ("
                            "id TEXT PRIMARY KEY, fecha TIMESTAMPTZ DEFAULT NOW())"
                        )
                        _tabla_ids_lista = True
                    cur.execute(
                        "INSERT INTO mensajes_procesados (id) VALUES (%s) "
                        "ON CONFLICT (id) DO NOTHING",
                        (msg_id,),
                    )
                    return cur.rowcount == 0  # 0 = ya existia
        finally:
            conn.close()
    except Exception as e:
        print("Memoria: error revisando mensaje repetido:", e, flush=True)
        return False


def opcion_3_cliente_conocido(negocio):
    """Opcion 3 para alguien que ya nos dijo su negocio: no se lo volvemos a pedir."""
    return (
        "🙌 ¡Con gusto! Un asesor de TuVozDigital te escribirá muy pronto "
        "a este mismo número.\n\n"
        f"Ya tenemos anotado tu negocio: _{negocio}_. "
        "Si quieres agregar algo más, escríbelo aquí."
    )


# ---------- Logica del bot ----------

def reenviar_desde_admin(texto):
    """Jaime responde a un cliente escribiendo:  #50212345678 su mensaje"""
    partes = texto.strip()[1:].split(" ", 1)
    if len(partes) == 2 and partes[0].isdigit() and partes[1].strip():
        destino, mensaje = partes[0], partes[1].strip()
        if enviar_mensaje(destino, mensaje):
            enviar_mensaje(ADMIN_NUMBER, f"✅ Enviado a +{destino}")
        else:
            enviar_mensaje(
                ADMIN_NUMBER,
                f"❌ No se pudo enviar a +{destino}. Puede que hayan pasado más de "
                "24 horas desde su último mensaje; en ese caso escríbele desde tu WhatsApp.",
            )
    else:
        enviar_mensaje(
            ADMIN_NUMBER,
            "Para responder a un cliente escribe así:\n#50212345678 Hola, soy Jaime de TuVozDigital...",
        )


def aviso_asesor(numero, cliente, negocio_conocido):
    """Aviso a Jaime de que un cliente pidio asesor (igual que antes)."""
    datos_extra = ""
    if cliente and cliente.get("nombre"):
        datos_extra += f"Nombre: {cliente['nombre']}\n"
    if negocio_conocido:
        datos_extra += f"Negocio: {negocio_conocido}\n"
    if cliente:
        datos_extra += "(Cliente que ya había escrito antes)\n"
    avisar_admin(
        "🔔 *Nuevo cliente pide asesor*\n"
        f"Número: +{numero}\n"
        f"{datos_extra}"
        f"Abrir su chat: https://wa.me/{numero}\n\n"
        "Para responderle desde aquí escribe:\n"
        f"#{numero} tu mensaje",
        numero,
        "pidió hablar con un asesor",
    )


def aviso_cita(numero, cliente, texto, urgente):
    titulo = "🚨 *URGENCIA: cliente con dolor, ofrecer cita HOY*" if urgente else "📅 *Cliente quiere una cita*"
    nombre = f"Nombre: {cliente['nombre']}\n" if cliente and cliente.get("nombre") else ""
    avisar_admin(
        f"{titulo}\n"
        f"Número: +{numero}\n"
        f"{nombre}"
        f"Escribió: {texto}\n"
        f"Abrir su chat: https://wa.me/{numero}\n\n"
        f"Responder: #{numero} tu mensaje",
        numero,
        ("URGENCIA - " if urgente else "pide cita - ") + texto,
    )


def aviso_demo(numero, nombre_perfil):
    """Aviso a Jaime de que alguien empezo a probar a Valeria, para darle seguimiento."""
    nombre = f"Nombre en WhatsApp: {nombre_perfil}\n" if nombre_perfil else ""
    avisar_admin(
        "💇 *Alguien está probando a Valeria*\n"
        f"Número: +{numero}\n"
        f"{nombre}"
        f"Abrir su chat: https://wa.me/{numero}\n\n"
        f"Responder: #{numero} tu mensaje",
        numero,
        "empezó la demo de Valeria (salón de belleza)",
    )


def procesar(numero, texto, tipo, nombre_perfil=None, con_voz=False):
    """Contesta UN solo mensaje al cliente por cada mensaje que escribe.
    Orden: 1) la pregunta nueva  2) lo que estaba pendiente  3) el menu.
    La memoria solo ayuda (nombre, negocio); nunca contesta en lugar de la pregunta nueva."""
    global ultimo_mensaje_admin
    t = (texto or "").strip().lower()

    # Cada vez que Jaime escribe al bot se abre la ventana de 24 horas
    if numero == ADMIN_NUMBER:
        ultimo_mensaje_admin = time.time()

    # Jaime respondiendo a un cliente
    if numero == ADMIN_NUMBER and (texto or "").strip().startswith("#"):
        reenviar_desde_admin(texto)
        return

    # Demo del salon. "demo salon": SOLO el numero de Jaime.
    # "quiero probar valeria": cualquier persona, con limite de tiempo y mensajes.
    # Se sale con "salir demo". No usa la memoria de clientes.
    if salon is not None:
        try:
            demo = salon.atender_demo(
                numero, texto, tipo, por_audio=con_voz,
                es_admin=bool(ADMIN_NUMBER) and numero == ADMIN_NUMBER,
                al_vencer=enviar_mensaje,  # manda la despedida a los 15 minutos
            )
        except Exception as e:
            print("Salon: fallo la demo, contesta el agente normal:", e, flush=True)
            demo = None
        if demo:
            # Nota de voz recibe voz; al confirmar la cita, tambien el resumen escrito.
            # Si la voz falla, se contesta por escrito.
            con_audio = False
            if con_voz and demo.get("hablado"):
                try:
                    audio = generar_voz(demo["hablado"])
                    media_id = subir_audio_whatsapp(audio) if audio else None
                    con_audio = bool(media_id and llamar_api({
                        "messaging_product": "whatsapp",
                        "to": numero,
                        "type": "audio",
                        "audio": {"id": media_id},
                    }))
                except Exception as e:
                    print("Salon: fallo la voz, se contesta por escrito:", e, flush=True)
            if not con_audio or demo.get("resumen"):
                enviar_mensaje(numero, demo["texto"] + ("\n\n" + MENU if demo["termino"] else ""))
            if demo.get("despedida"):  # llego al limite de mensajes
                enviar_mensaje(numero, demo["despedida"])
            if demo.get("prospecto_nuevo"):
                aviso_demo(numero, nombre_perfil)
            return

    estado = estado_clientes.get(numero)

    # ---- Memoria: leer lo que sabemos (solo para ayudar, no para contestar) ----
    cliente = leer_cliente(numero)  # None si es nuevo (o si la memoria falla)
    regresa = es_cliente_que_regresa(cliente)
    negocio_conocido = (cliente or {}).get("negocio")

    # ---- Que pide AHORA el cliente ----
    if t in ("1", "2", "3"):
        intencion = {"1": "info", "2": "precios", "3": "asesor"}[t]
    elif t in SALUDOS:
        intencion = "saludo"
    elif tipo == "text":
        intencion = detectar_intencion(texto)
    else:
        intencion = None

    # ---- Guardar en memoria ----
    negocio_nuevo = None
    if (estado == "esperando" and intencion is None and tipo == "text" and texto
            and not negocio_conocido):
        negocio_nuevo = " ".join(texto.split())[:200]
    guardar_cliente(
        numero,
        nombre=detectar_nombre(texto),
        nombre_perfil=nombre_perfil,
        opcion=OPCION_DE_INTENCION.get(intencion),
        negocio=negocio_nuevo,
    )

    respuesta = None  # el UNICO mensaje que se le manda al cliente

    # 1) Saludo o "menu": vuelve al inicio
    if intencion == "saludo":
        estado_clientes.pop(numero, None)
        if regresa and t not in PALABRAS_MENU:
            respuesta = mensaje_bienvenida_regreso(cliente)
        else:
            respuesta = MENU

    # 2) Pregunta nueva: se contesta primero, aunque antes haya pedido otra cosa
    elif intencion is not None:
        if estado == "con_asesor":
            # El asesor igual ve lo que escribio
            avisar_admin(
                f"💬 *Mensaje de +{numero}:*\n{texto}\n\n"
                f"Responder: #{numero} tu mensaje",
                numero,
                texto,
            )
        estado_clientes.pop(numero, None)

        if intencion == "info":
            respuesta = OPCION_1
        elif intencion == "precios":
            respuesta = OPCION_2
        elif intencion == "ubicacion":
            respuesta = UBICACION
        elif intencion in ("cita", "urgencia"):
            estado_clientes[numero] = "esperando_cita"
            respuesta = URGENCIA if intencion == "urgencia" else CITA
            aviso_cita(numero, cliente, texto or t, intencion == "urgencia")
        elif intencion == "asesor":
            estado_clientes[numero] = "esperando"
            respuesta = opcion_3_cliente_conocido(negocio_conocido) if negocio_conocido else OPCION_3
            aviso_asesor(numero, cliente, negocio_conocido)

    # 3) Lo que estaba pendiente: datos para la cita
    elif estado == "esperando_cita":
        contenido = texto if tipo == "text" else f"[envió un mensaje de tipo: {tipo}]"
        respuesta = GRACIAS_CITA
        estado_clientes[numero] = "con_asesor"
        avisar_admin(
            f"📅 *Datos para la cita de +{numero}:*\n{contenido}\n\n"
            f"Responder: #{numero} tu mensaje",
            numero,
            contenido,
        )

    # 3) Lo que estaba pendiente: ya pidio asesor, reenviar lo que escriba
    elif estado in ("esperando", "con_asesor"):
        contenido = texto if tipo == "text" else f"[envió un mensaje de tipo: {tipo}]"
        if estado == "esperando":
            respuesta = GRACIAS_DATOS
            estado_clientes[numero] = "con_asesor"
        avisar_admin(
            f"💬 *Mensaje de +{numero}:*\n{contenido}\n\n"
            f"Responder: #{numero} tu mensaje",
            numero,
            contenido,
        )

    # 4) No entendimos: mostrar el menu (con su nombre si ya lo conocemos)
    else:
        respuesta = mensaje_bienvenida_regreso(cliente) if regresa else MENU

    # Un solo mensaje, siempre (con voz si el cliente mando audio)
    if respuesta:
        responder(numero, respuesta, con_voz)


# ---------- Rutas ----------

@app.route("/", methods=["GET"])
def inicio():
    return "Bot TuVozDigital activo", 200


@app.route("/webhook", methods=["GET"])
def verify():
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge")

    if mode == "subscribe" and token == VERIFY_TOKEN:
        return challenge, 200
    return "Token incorrecto", 403


@app.route("/webhook", methods=["POST"])
def recibir():
    data = request.get_json(silent=True) or {}
    try:
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                # Nombre de perfil de WhatsApp de cada numero (si Meta lo manda)
                perfiles = {}
                for c in value.get("contacts", []):
                    perfiles[c.get("wa_id")] = (c.get("profile") or {}).get("name")
                for msg in value.get("messages", []):
                    numero = msg.get("from")
                    tipo = msg.get("type", "")
                    texto = msg.get("text", {}).get("body", "") if tipo == "text" else ""
                    print("Mensaje de", numero, ":", texto or f"[{tipo}]", flush=True)
                    # Contestamos "OK" a Meta de inmediato y el bot trabaja aparte,
                    # asi Meta no vuelve a mandar el mismo mensaje.
                    threading.Thread(
                        target=atender_mensaje,
                        args=(msg.get("id"), numero, texto, tipo, perfiles.get(numero),
                              (msg.get("audio") or {}).get("id")),
                        daemon=True,
                    ).start()
    except Exception as e:
        print("Error procesando mensaje:", e, flush=True)
    return "OK", 200


def atender_mensaje(msg_id, numero, texto, tipo, nombre_perfil, media_id=None):
    try:
        if ya_procesado(msg_id):
            print("Mensaje repetido de Meta, no se contesta otra vez:", msg_id, flush=True)
            return
        # Audio: se baja, se convierte a texto y sigue como mensaje escrito normal
        if tipo == "audio":
            transcrito = None
            print("Audio recibido de", numero, "- id:", media_id, flush=True)
            if media_id:
                datos, tipo_audio = descargar_audio(media_id)
                if datos:
                    transcrito = transcribir_audio(datos, tipo_audio)
            if not transcrito:
                # En la demo del salon contesta Valeria, de usted
                if salon is not None and salon.en_demo(numero):
                    despedida = salon.audio_no_entendido(numero)  # tambien cuenta como mensaje
                    responder(numero, salon.NO_ESCUCHE, con_voz=True)
                    if despedida:
                        enviar_mensaje(numero, despedida)
                    return
                # No se entendio: un solo mensaje corto al cliente (con voz)
                responder(numero, NO_TE_ESCUCHE, con_voz=True)
                if estado_clientes.get(numero) == "con_asesor":
                    avisar_admin(
                        f"🎤 *+{numero} mandó un audio que no se entendió.*\n"
                        f"Abrir su chat: https://wa.me/{numero}",
                        numero,
                        "mandó un audio que no se entendió",
                    )
                return
            procesar(numero, transcrito, "text", nombre_perfil, con_voz=True)
            return
        procesar(numero, texto, tipo, nombre_perfil)
    except Exception as e:
        print("Error procesando mensaje:", e, flush=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
