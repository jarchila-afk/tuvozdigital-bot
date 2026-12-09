from flask import Flask, request
import os
import json
import urllib.request
import urllib.error
import time
import re

try:
    import psycopg2
except Exception:  # si no esta instalado, el bot sigue funcionando sin memoria
    psycopg2 = None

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
    "1️⃣ ¿Qué hace un chatbot por mi negocio?\n"
    "2️⃣ Planes y precios\n"
    "3️⃣ Hablar con un asesor"
)

OPCION_1 = (
    "🤖 Un chatbot de WhatsApp:\n\n"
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
    nombre = cliente.get("nombre")
    saludo = f"¡Hola de nuevo, {nombre}! 👋" if nombre else "¡Hola de nuevo! 👋 Qué gusto saludarte otra vez."
    opcion = cliente.get("opcion")
    negocio = cliente.get("negocio")

    if opcion == "3":
        detalle = "La vez pasada pediste hablar con un asesor"
        if negocio:
            detalle += f" sobre tu negocio (_{negocio}_)"
        return (
            f"{saludo}\n\n{detalle}.\n\n"
            "¿Quieres que el asesor te vuelva a contactar?\n"
            "Escribe *3* para hablar con un asesor o *menu* para ver todas las opciones."
        )

    if opcion in ("1", "2"):
        return (
            f"{saludo}\n\n"
            f"La vez pasada preguntaste por *{NOMBRE_OPCION[opcion]}*. "
            "¿Quieres seguir con eso o hablar con un asesor?\n\n"
            f"Escribe *{opcion}* para seguir con eso, *3* para hablar con un asesor "
            "o *menu* para ver todas las opciones."
        )

    return (
        f"{saludo}\n\n¿En qué te puedo ayudar hoy?\n"
        "Escribe *3* para hablar con un asesor o *menu* para ver todas las opciones."
    )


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


def procesar(numero, texto, tipo, nombre_perfil=None):
    global ultimo_mensaje_admin
    t = (texto or "").strip().lower()

    # Cada vez que Jaime escribe al bot se abre la ventana de 24 horas
    if numero == ADMIN_NUMBER:
        ultimo_mensaje_admin = time.time()

    # Jaime respondiendo a un cliente
    if numero == ADMIN_NUMBER and (texto or "").strip().startswith("#"):
        reenviar_desde_admin(texto)
        return

    estado = estado_clientes.get(numero)

    # ---- Memoria: leer lo que sabemos y guardar este mensaje ----
    cliente = leer_cliente(numero)  # None si es nuevo (o si la memoria falla)
    regresa = es_cliente_que_regresa(cliente)
    negocio_conocido = (cliente or {}).get("negocio")

    opcion_elegida = t if t in ("1", "2", "3") else None
    negocio_nuevo = None
    if (estado == "esperando" and tipo == "text" and texto and not negocio_conocido
            and t not in SALUDOS and not opcion_elegida):
        negocio_nuevo = " ".join(texto.split())[:200]
    guardar_cliente(
        numero,
        nombre=detectar_nombre(texto),
        nombre_perfil=nombre_perfil,
        opcion=opcion_elegida,
        negocio=negocio_nuevo,
    )

    # Saludos o "menu": vuelve al inicio
    if t in SALUDOS:
        estado_clientes.pop(numero, None)
        if regresa and t not in PALABRAS_MENU:
            # Cliente que ya conocemos: lo saludamos sin repetir todo
            enviar_mensaje(numero, mensaje_bienvenida_regreso(cliente))
        else:
            enviar_mensaje(numero, MENU)
        return

    if t == "1":
        enviar_mensaje(numero, OPCION_1)
        return
    if t == "2":
        enviar_mensaje(numero, OPCION_2)
        return
    if t == "3":
        estado_clientes[numero] = "esperando"
        if negocio_conocido:
            enviar_mensaje(numero, opcion_3_cliente_conocido(negocio_conocido))
        else:
            enviar_mensaje(numero, OPCION_3)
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
        return

    # Cliente que ya pidio asesor: reenviar lo que escriba
    if estado in ("esperando", "con_asesor"):
        contenido = texto if tipo == "text" else f"[envió un mensaje de tipo: {tipo}]"
        if estado == "esperando":
            enviar_mensaje(numero, GRACIAS_DATOS)
            estado_clientes[numero] = "con_asesor"
        avisar_admin(
            f"💬 *Mensaje de +{numero}:*\n{contenido}\n\n"
            f"Responder: #{numero} tu mensaje",
            numero,
            contenido,
        )
        return

    # Cualquier otra cosa: mostrar el menu (o saludo de regreso si ya lo conocemos)
    if regresa:
        enviar_mensaje(numero, mensaje_bienvenida_regreso(cliente))
    else:
        enviar_mensaje(numero, MENU)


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
                    procesar(numero, texto, tipo, perfiles.get(numero))
    except Exception as e:
        print("Error procesando mensaje:", e, flush=True)
    return "OK", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))