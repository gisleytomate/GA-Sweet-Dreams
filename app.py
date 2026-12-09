
from flask.sessions import SecureCookieSessionInterface
from flask import Flask, render_template, request, redirect, url_for, abort, jsonify, session, flash
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from bson import ObjectId, Binary
from bson.errors import InvalidId
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from datetime import datetime, timezone, timedelta
import os
from dotenv import load_dotenv
import hmac
import secrets
from functools import wraps
from werkzeug.security import check_password_hash, generate_password_hash
from pymongo.errors import DuplicateKeyError
import re

import io
import base64
import qrcode
from flask import send_file, send_from_directory

from reservas_temporales import (
    reservar_producto,
    cancelar_reserva,
    liberar_reservas_vencidas,
    reducir_reserva
)

from confirmar_reservas import (
    confirmar_pedido_con_reservas,
    ReservaNoDisponible
)

import uuid
from io import BytesIO
from PIL import Image, UnidentifiedImageError

from urllib.parse import quote



# Cargar variables privadas desde el archivo .env
load_dotenv(override=False)

app = Flask(__name__)
app.secret_key = os.environ["SECRET_KEY"]


# Cookies independientes para la tienda y la plataforma empresarial.
def es_business(req):
    ruta = req.path.rstrip('/') or '/'
    return (ruta == '/business' or ruta.startswith('/business/')
            or ruta in {'/login', '/logout', '/admin', '/empleado', '/agregar'}
            or ruta.startswith(('/admin/', '/empleado/', '/editar/', '/eliminar/'))
            or (ruta.startswith('/api/') and req.method != 'GET'))

# Mount each installed portal under a non-overlapping URL namespace.
# Flask keeps its original routes and authorization checks; SCRIPT_NAME makes
# url_for generate links and form actions inside the selected portal.
class PortalMount:
    prefixes = ('/sweet-app', '/business-app')

    def __init__(self, application):
        self.application = application

    def __call__(self, environ, start_response):
        from werkzeug.wrappers import Response
        path = environ.get('PATH_INFO', '/')
        method = environ.get('REQUEST_METHOD', 'GET')
        prefix = next((p for p in self.prefixes if path == p or path.startswith(p + '/')), '')
        route = path[len(prefix):] or '/' if prefix else path
        if prefix and route == '/':
            route = '/business' if prefix == '/business-app' else '/tienda'
        shared = route.startswith(('/static/', '/api/')) or route == '/service-worker.js'
        business = (route.rstrip('/') in {'/business', '/login', '/logout', '/admin', '/empleado', '/agregar'}
                    or route.startswith(('/business/', '/admin/', '/empleado/', '/editar/', '/eliminar/')))
        target = '/business-app' if business else '/sweet-app'
        if not shared and prefix != target and (prefix or method in ('GET', 'HEAD')):
            location = target + quote(route, safe='/')
            if environ.get('QUERY_STRING'):
                location += '?' + environ['QUERY_STRING']
            return Response('', status=307, headers={'Location': location, 'Cache-Control': 'no-store'})(environ, start_response)
        if prefix:
            environ = environ.copy()
            environ['SCRIPT_NAME'] = environ.get('SCRIPT_NAME', '') + prefix
            environ['PATH_INFO'] = route
        return self.application(environ, start_response)

app.wsgi_app = PortalMount(app.wsgi_app)

class SesionesSeparadas(SecureCookieSessionInterface):
    def get_cookie_name(self, app):
        return 'ga_business_session' if es_business(request) else 'ga_cliente_session'

app.session_interface = SesionesSeparadas()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                  SESSION_COOKIE_SECURE=os.environ.get('RENDER') == 'true')

@app.after_request
def no_cache_cliente(respuesta):
    if request.endpoint != "static":
        respuesta.headers["Cache-Control"] = "no-store"
    respuesta.headers["X-Content-Type-Options"] = "nosniff"
    respuesta.headers["X-Frame-Options"] = "DENY"
    respuesta.headers["Referrer-Policy"] = "same-origin"
    if app.config["SESSION_COOKIE_SECURE"]:
        respuesta.headers["Strict-Transport-Security"] = "max-age=31536000"
    return respuesta

@app.route('/service-worker.js')
def pwa_worker():
    respuesta = send_from_directory(os.path.join(app.static_folder, 'pwa'), 'worker.js', mimetype='application/javascript')
    respuesta.headers['Service-Worker-Allowed'] = '/'
    respuesta.headers['Cache-Control'] = 'no-store'
    return respuesta

@app.context_processor
def contexto_portal():
    return {'portal_business': es_business(request)}

# WhatsApp oficial de G&A Sweet Dreams
WHATSAPP_NEGOCIO = "529984925174"



# Configuración de fotografías de productos
app.config["UPLOAD_FOLDER"] = os.path.join(
    app.root_path, "static", "uploads"
)

# Tamaño máximo de solicitud: 5 MB
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024

# Formatos de imagen permitidos
EXTENSIONES_PERMITIDAS = {"jpg", "jpeg", "png", "webp"}

# Crear la carpeta de fotografías si no existe
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)


def guardar_imagen(archivo):
    if not archivo or not archivo.filename:
        raise ValueError("Selecciona una fotografía del postre.")

    extension = archivo.filename.rsplit(".", 1)[-1].lower()

    if extension not in EXTENSIONES_PERMITIDAS:
        raise ValueError("Solo se permiten imágenes JPG, PNG o WEBP.")

    try:
        archivo.stream.seek(0)

        with Image.open(archivo.stream) as imagen:
            if imagen.width * imagen.height > 16000000:
                raise ValueError("La fotografía supera el tamaño permitido de 16 megapíxeles.")
            imagen.verify()

        archivo.stream.seek(0)

        with Image.open(archivo.stream) as imagen:
            formato = imagen.format

        formatos_validos = {
            "JPEG": "jpg",
            "PNG": "png",
            "WEBP": "webp"
        }

        if formato not in formatos_validos:
            raise ValueError("El archivo no es una imagen permitida.")

        nombre = f"{uuid.uuid4().hex}.{formatos_validos[formato]}"
        ruta = os.path.join(app.config["UPLOAD_FOLDER"], nombre)

        archivo.stream.seek(0)
        fotos_productos.insert_one({"_id": nombre, "contenido": Binary(archivo.stream.read()), "formato": formatos_validos[formato]})

        return nombre

    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ValueError("La fotografía seleccionada no es válida.")





# Protección CSRF para formularios
@app.context_processor
def agregar_token_csrf():
    def csrf_token():
        if "_csrf_token" not in session:
            session["_csrf_token"] = secrets.token_hex(32)
        return session["_csrf_token"]

    return {"csrf_token": csrf_token}



@app.before_request
def verificar_csrf():
    protegidas = {"acceso", "entrar_cliente", "inicio", "catalogo", "consultar_disponibilidad", "ficha_producto", "agregar_carrito", "actualizar_carrito", "vaciar_carrito", "ver_carrito", "modalidad_entrega", "checkout", "finalizar_pedido", "mis_pedidos", "perfil_cliente", "pedido_confirmado", "qr_pedido", "ayuda"}
    if request.endpoint in protegidas and not cliente_actual():
        return redirect(url_for("login_cliente"))
    rutas_cliente = {"inicio", "catalogo", "agregar_carrito", "actualizar_carrito", "vaciar_carrito", "ver_carrito", "checkout", "finalizar_pedido", "mis_pedidos"}
    if request.endpoint in rutas_cliente and session.get("rol") != "cliente":
        session["rol"] = "cliente"
    if es_business(request) and session.get("rol") == "empleado":
        empleado = empleado_actual()
        if not empleado:
            session.clear()
            return redirect(url_for("login", rol="empleado"))
        session["puesto"] = empleado["puesto"]
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):

        if request.path.startswith("/api/") and not session.get("es_admin"):
            return jsonify({
                "error": "Debes iniciar sesión como administrador."
                }), 401

        token_guardado = session.get("_csrf_token", "")

        if request.path.startswith("/api/"):
            token_enviado = request.headers.get(
                "X-CSRF-Token", ""
            )
        else:
            token_enviado = request.form.get(
                "_csrf_token", ""
            )

        if not token_guardado or not secrets.compare_digest(
            token_guardado, token_enviado
        ):
            abort(400, description="Token de seguridad inválido.")



# Credenciales del administrador
ADMIN_USUARIO = os.environ.get("ADMIN_USUARIO")
ADMIN_PASSWORD_HASH = os.environ.get("ADMIN_PASSWORD_HASH")


def administrador_requerido(funcion):
    @wraps(funcion)
    def protegida(*args, **kwargs):
        if not session.get("es_admin"):
            if request.path.startswith("/api/"):
                return jsonify({
                    "error": "Debes iniciar sesión como administrador."
                }), 401

            return redirect(url_for("login"))

        return funcion(*args, **kwargs)

    return protegida


@app.route("/login", methods=["GET", "POST"])
@app.route("/business/login", methods=["GET", "POST"])
def login():
    rol = request.args.get("rol", "admin")
    if rol not in ("admin", "empleado"):
        abort(404)
    if rol == "empleado" and session.get("rol") == "empleado":
        return redirect(url_for("portal_reparto" if session.get("puesto") == "repartidor" else "panel_empleado"))
    if rol == "admin" and session.get("es_admin"):
        return redirect(url_for("centro_admin"))

    error = None

    if request.method == "POST":
        usuario = request.form.get("usuario", "").strip()
        contrasena = request.form.get("contrasena", "")

        if len(usuario)>254 or len(contrasena)>128:
            return render_template("login.html", error="Usuario o contraseña demasiado largos.", rol=rol)
        if rol == "empleado":
            empleado = empleados.find_one({"correo": usuario.lower()})
            if empleado and empleado.get("activo") and check_password_hash(empleado["password_hash"], contrasena):
                session.clear()
                session.update(rol="empleado", empleado_id=str(empleado["_id"]), usuario=empleado["correo"], puesto=empleado["puesto"], version_empleado=empleado.get("version", 0))
                return redirect(url_for("portal_reparto" if empleado["puesto"] == "repartidor" else "panel_empleado"))
            return render_template("login.html", error=("Completa el correo y la contraseña." if not usuario or not contrasena else "Usuario incorrecto. Verifica tu correo." if not empleado else "Tu cuenta está desactivada. Contacta al administrador." if not empleado.get("activo") else "Contraseña incorrecta. Vuelve a intentarlo."), rol=rol)
        usuario_config = ADMIN_USUARIO if rol == "admin" else os.environ.get("EMPLEADO_USUARIO")
        hash_config = ADMIN_PASSWORD_HASH if rol == "admin" else os.environ.get("EMPLEADO_PASSWORD_HASH")
        usuario_valido = (
            usuario_config is not None
            and hmac.compare_digest(usuario.encode("utf-8"), usuario_config.encode("utf-8"))
        )

        contrasena_valida = (
            hash_config is not None
            and check_password_hash(
                hash_config,
                contrasena
            )
        )

        if usuario_valido and contrasena_valida:
            session.clear()
            session["rol"] = rol
            session["usuario"] = usuario
            session["es_admin"] = rol == "admin"
            return redirect(url_for("centro_admin" if rol == "admin" else "panel_empleado"))

        error = "Completa el usuario y la contraseña." if not usuario or not contrasena else "Usuario incorrecto. Vuelve a intentarlo." if not usuario_valido else "Contraseña incorrecta. Vuelve a intentarlo."

    return render_template("login.html", error=error, rol=rol)


@app.route("/logout", methods=["POST"])
@app.route("/business/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("business"))



# Base de datos independiente
MONGO_URI = os.environ.get(
    "MONGO_URI",
    "mongodb://127.0.0.1:27017/"
)

cliente = MongoClient(
    MONGO_URI,
    serverSelectionTimeoutMS=3000,
    tz_aware=True
)

# Permitir una base de datos diferente para las pruebas
NOMBRE_BASE_DATOS = os.environ.get(
    "MONGO_DB_NAME",
    "ga_sweet_dreams"
)

base_datos = cliente[NOMBRE_BASE_DATOS]

productos = base_datos["productos"]
fotos_productos = base_datos["fotos_productos"]

@app.get("/static/uploads/<nombre>")
def foto_producto(nombre):
    if not re.fullmatch(r"[a-f0-9]{32}\.(jpg|png|webp)", nombre):
        abort(404)
    foto = fotos_productos.find_one({"_id": nombre})
    if foto:
        return send_file(BytesIO(foto["contenido"]), mimetype={"jpg":"image/jpeg","png":"image/png","webp":"image/webp"}[foto["formato"]], max_age=86400)
    from flask import send_from_directory
    return send_from_directory(app.config["UPLOAD_FOLDER"], nombre)

pedidos = base_datos["pedidos"]
cuentas_clientes = base_datos["clientes"]
config_envios = base_datos["configuracion"]
empleados = base_datos["empleados"]

def empleado_actual():
    try:
        return empleados.find_one({"_id": ObjectId(session.get("empleado_id", "")), "activo": True, "version": session.get("version_empleado", -1)})
    except (InvalidId, TypeError):
        return None

def puesto_requerido(puesto):
    def decorador(funcion):
        @wraps(funcion)
        def protegida(*args, **kwargs):
            if session.get("rol") != "empleado":
                return redirect(url_for("login", rol="empleado"))
            e = empleado_actual()
            if not e or e["puesto"] != puesto:
                abort(403)
            return funcion(*args, **kwargs)
        return protegida
    return decorador

@app.route("/business/empleados", methods=["GET", "POST"])
@administrador_requerido
def gestionar_empleados():
    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        correo = request.form.get("correo", "").strip().lower()
        telefono = request.form.get("telefono", "").strip()
        puesto = request.form.get("puesto")
        clave = request.form.get("contrasena", "")
        identificador = request.form.get("id", "")
        if not (2 <= len(nombre) <= 100 and len(correo) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", correo) and 7 <= len(telefono) <= 25 and puesto in ("cajero", "repartidor") and (8 <= len(clave) <= 128 or (identificador and not clave))):
            flash("Revisa los datos. La contraseña nueva debe tener entre 8 y 128 caracteres.", "danger")
        else:
            datos = dict(nombre=nombre, correo=correo, telefono=telefono, puesto=puesto, actualizado=datetime.now(timezone.utc))
            if clave: datos["password_hash"] = generate_password_hash(clave)
            try:
                empleados.create_index("correo", unique=True)
                if identificador:
                    resultado = empleados.update_one({"_id": ObjectId(identificador)}, {"$set": datos, "$inc": {"version": 1}})
                    if not resultado.matched_count: abort(404)
                else:
                    oid = ObjectId()
                    empleados.insert_one(dict(datos, _id=oid, numero="EMP-"+str(oid).upper(), activo=True, version=0, creado=datetime.now(timezone.utc)))
                flash("Empleado guardado correctamente.", "success")
            except DuplicateKeyError:
                flash("Ese correo ya está registrado.", "danger")
            except (InvalidId, TypeError):
                abort(400)
        return redirect(url_for("gestionar_empleados"))
    lista = list(empleados.find({}, {"password_hash": 0}).sort("nombre", 1))
    periodo, inicio, fin = periodo_business()
    ventas = {str(x["_id"]): x for x in resumen_ventas(inicio, fin, True)}
    return render_template("empleados_admin.html", empleados=lista, ventas=ventas, periodo=periodo, periodos=PERIODOS_BUSINESS)

@app.post("/business/empleados/<id>/estado")
@administrador_requerido
def estado_empleado(id):
    try: oid = ObjectId(id)
    except InvalidId: abort(404)
    activo = request.form.get("activo")
    if activo not in ("0", "1"): abort(400)
    resultado = empleados.update_one({"_id": oid}, {"$set": {"activo": activo == "1", "actualizado": datetime.now(timezone.utc), **({"jornada_estado":"fuera"} if activo == "0" else {})}, "$inc": {"version": 1}})
    if not resultado.matched_count: abort(404)
    flash("Estado de la cuenta actualizado.", "success")
    return redirect(url_for("gestionar_empleados"))

def tarifas_envio():
    return config_envios.find_one({"_id": "envios"}) or {"tarifa": 4000, "minimo": 50000, "gratis": True}

def resumen_envio(subtotal):
    cfg = tarifas_envio()
    modalidad = session.get("modalidad", "tienda")
    envio = 0 if modalidad == "tienda" or (cfg["gratis"] and subtotal >= cfg["minimo"]) else cfg["tarifa"]
    return dict(modalidad=modalidad, subtotal=subtotal, envio=envio, total=subtotal+envio, cfg=cfg)

@app.route("/modalidad", methods=["GET", "POST"])
def modalidad_entrega():
    if session.get("rol") != "cliente":
        session["rol"] = "cliente"
    if request.method == "POST":
        modalidad = request.form.get("modalidad")
        if modalidad not in ("tienda", "domicilio"):
            abort(400)
        session["modalidad"] = modalidad
        return redirect(url_for("checkout"))
    return redirect(url_for("ver_carrito"))

@app.route("/admin/envios", methods=["GET", "POST"])
@administrador_requerido
def administrar_envios():
    if request.method == "POST":
        from decimal import Decimal, InvalidOperation
        try:
            valores = [Decimal(request.form.get(k, ""))*100 for k in ("tarifa", "minimo")]
            if any(not v.is_finite() or v < 0 or v > 100000000 or v != v.to_integral_value() for v in valores):
                raise ValueError()
        except (InvalidOperation, ValueError):
            abort(400, description="Importes no válidos.")
        config_envios.update_one({"_id": "envios"}, {"$set": {"tarifa": int(valores[0]), "minimo": int(valores[1]), "gratis": request.form.get("gratis") == "1"}}, upsert=True)
        return redirect(url_for("administrar_envios"))
    return render_template("envios.html", cfg=tarifas_envio())

reservas = base_datos["reservas"]


# Identificar las reservas temporales de cada visitante
def obtener_id_reserva():
    reserva_id = session.get("reserva_id")

    if not isinstance(reserva_id, str) or not reserva_id:
        reserva_id = uuid.uuid4().hex
        session["reserva_id"] = reserva_id

    return reserva_id




CATEGORIAS = [
    "Pasteles",
    "Cupcakes",
    "Galletas",
    "Cheesecakes",
    "Macarons",
    "Postres especiales"
]

ESTADOS = ["Disponible", "Agotado", "Por encargo"]



def validar_producto(datos):
    nombre = str(datos.get("nombre") or "").strip()
    categoria = str(datos.get("categoria") or "").strip()
    estado = str(datos.get("estado") or "").strip()

    from decimal import Decimal, InvalidOperation

    try:
        precio = Decimal(str(datos.get("precio") or "").strip())
    except InvalidOperation:
        raise ValueError("Ingresa un precio válido.")

    if not precio.is_finite() or not 0 < precio <= 1000000:
        raise ValueError("El precio debe ser mayor que cero y no superar $1,000,000.")

    if precio.as_tuple().exponent < -2:
        raise ValueError("El precio debe tener máximo dos decimales.")

    precio_centavos = int(precio * 100)

    if not nombre or not categoria or not estado:
        raise ValueError("Completa nombre, categoría y estado.")

    if len(nombre) > 80:
        raise ValueError("El nombre no puede superar 80 caracteres.")

    if categoria not in CATEGORIAS:
        raise ValueError("Selecciona una categoría válida.")

    if estado not in ESTADOS:
        raise ValueError("Selecciona un estado válido.")

    # Validar las existencias del producto
    existencias_texto = str(
        datos.get("existencias") if datos.get("existencias") is not None else ""
    ).strip()

    if not existencias_texto.isdecimal():
        raise ValueError(
            "Las existencias deben ser un número entero no negativo."
        )

    existencias = int(existencias_texto)

    if existencias > 100000:
        raise ValueError(
            "Las existencias no pueden superar 100000 unidades."
        )

    return {
        "nombre": nombre,
        "categoria": categoria,
        "estado": estado,
        "precio_centavos": precio_centavos,
        "existencias": existencias
    }



def leer_formulario():
    try:
        return validar_producto(request.form)
    except ValueError as error:
        abort(400, description=str(error))


def buscar_producto(id):
    if not ObjectId.is_valid(id):
        abort(404, description="El ID del producto no es válido.")

    producto = productos.find_one({"_id": ObjectId(id)})

    if producto is None:
        abort(404, description="El producto no existe.")

    return producto


def convertir_json(producto):
    return {
        "id": str(producto["_id"]),
        "nombre": producto["nombre"],
        "categoria": producto["categoria"],
        "estado": producto["estado"]
    }



# Página de bienvenida
@app.route("/")
def acceso():
    session["rol"] = "cliente"
    return redirect(url_for("inicio"))

@app.route('/business')
def business():
    if session.get("es_admin"): return redirect(url_for("centro_admin"))
    return render_template('acceso.html')

@app.route('/business/reparto')
@puesto_requerido("repartidor")
def portal_reparto():
    return panel_operativo()

@app.route("/cliente", methods=["POST"])
def entrar_cliente():
    session["rol"] = "cliente"
    return redirect(url_for("inicio"))

@app.route("/empleado")
@app.route("/business/caja")
@puesto_requerido("cajero")
def panel_empleado():
    if session.get("rol") != "empleado":
        return redirect(url_for("login", rol="empleado"))
    return panel_operativo()

@app.route("/tienda")
def inicio():
    if not session.pop("mostrar_bienvenida", False):
        return redirect(url_for("catalogo"))
    destacados = list(
        productos.find({"estado": "Disponible"}).limit(4)
    )
    return render_template(
        "inicio.html",
        destacados=destacados
    )


# Catálogo público de la pastelería
def disponibilidad_catalogo():
    liberar_reservas_vencidas(cliente, productos, reservas)
    return {str(p['_id']): {'cantidad': max(0, p.get('existencias', 0)-p.get('reservadas', 0)), 'estado': p.get('estado'), 'precio': isinstance(p.get('precio_centavos'), int)} for p in productos.find({}, {'existencias':1,'reservadas':1,'estado':1,'precio_centavos':1})}


@app.route('/catalogo/disponibilidad')
def consultar_disponibilidad():
    respuesta = jsonify(disponibilidad_catalogo())
    respuesta.headers['Cache-Control'] = 'no-store'
    return respuesta


@app.route("/catalogo")
def catalogo():
    sincronizar_carrito()
    lista = list(productos.find().sort("nombre", 1))
    return render_template(
        "catalogo.html",
        productos=lista,
        categorias=CATEGORIAS,
        estados=ESTADOS
    )


# Ficha pública del producto para el código QR
@app.route("/ficha/<id>")
def ficha_producto(id):
    producto = buscar_producto(id)

    return render_template(
        "ficha_producto.html",
        producto=producto
    )
    

def sincronizar_carrito():
    liberar_reservas_vencidas(cliente, productos, reservas)
    rid = session.get("reserva_id")
    actual = {}
    if rid:
        for r in reservas.find({"reserva_id": rid, "estado": "activa", "vence_en": {"$gt": datetime.now(timezone.utc)}}):
            if type(r.get("cantidad")) is int and 1 <= r["cantidad"] <= 99:
                actual[str(r["producto_id"])] = r["cantidad"]
    if session.get("carrito", {}) != actual:
        session["carrito"] = actual
    return actual


# Agregar un producto al carrito
@app.route("/carrito/agregar/<id>", methods=["POST"])
def agregar_carrito(id):
    carrito = sincronizar_carrito()
    producto = buscar_producto(id)

    # Solo permitir productos disponibles y con precio
    if producto.get("estado") != "Disponible":
        return redirect(url_for("catalogo", sin_stock=1))

    if not isinstance(producto.get("precio_centavos"), int):
        abort(400, description="Este producto todavía no tiene precio.")

    # Carrito sincronizado con MongoDB


    try:
        cantidad = int(request.form.get("cantidad", "1"))
    except (ValueError, TypeError):
        abort(400, description="Cantidad no válida.")

    if not 1 <= cantidad <= 99:
        abort(400, description="Selecciona entre 1 y 99 unidades.")


    # Comprobar que la cantidad total no supere 99
    cantidad_actual = carrito.get(id, 0)

    if not isinstance(cantidad_actual, int):
        abort(400, description="Cantidad del carrito no válida.")

    if cantidad_actual + cantidad > 99:
        abort(400, description="No puedes agregar más de 99 unidades.")

    # Liberar reservas vencidas antes de consultar disponibilidad
    liberar_reservas_vencidas(cliente, productos, reservas)

    # Identificar al visitante
    reserva_id = obtener_id_reserva()


    # Reservar todas las unidades en una sola transacción
    try:
        aceptada = reservar_producto(
            cliente,
            productos,
            reservas,
            id,
            reserva_id,
            cantidad=cantidad
        )
    except ValueError as error:
        flash(str(error), "warning")
        return redirect(url_for("catalogo"))

    if not aceptada:
        return redirect(url_for("catalogo", sin_stock=1))

    # Actualizar el carrito solo después de reservar
    carrito[id] = cantidad_actual + cantidad



    # Guardar los cambios
    session["carrito"] = carrito
    flash("Producto agregado al carrito.", "success")

    return redirect(url_for("catalogo"))



@app.route("/carrito/actualizar/<id>", methods=["POST"])
def actualizar_carrito(id):
    carrito = sincronizar_carrito()

    if id not in carrito:
        flash("La reserva venció o el producto ya no está en el carrito.", "warning")
        return redirect(url_for("ver_carrito"))

    accion = request.form.get("accion")

    if accion not in ("aumentar", "disminuir", "eliminar"):
        abort(400, description="Acción no válida.")

    try:
        cantidad = int(carrito[id])
    except (ValueError, TypeError):
        abort(400, description="Cantidad no válida.")

    if not 1 <= cantidad <= 99:
        abort(400, description="Cantidad fuera del rango permitido.")

    # Liberar reservas vencidas
    liberar_reservas_vencidas(cliente, productos, reservas)

    reserva_id = session.get("reserva_id")

    if not reserva_id:
        abort(400, description="La reserva no existe o venció.")

    # Verificar que la reserva siga vigente
    from datetime import datetime, timezone

    reserva_actual = reservas.find_one({
        "reserva_id": reserva_id,
        "producto_id": ObjectId(id),
        "estado": "activa",
        "vence_en": {"$gt": datetime.now(timezone.utc)}
    })

    if reserva_actual is None:
        sincronizar_carrito()
        flash("Tu reserva venció. Agrega nuevamente el producto.", "warning")
        return redirect(url_for("ver_carrito"))

    if reserva_actual.get("cantidad") != cantidad:
        flash("La cantidad cambió. Revisa tu carrito actualizado.", "warning")
        return redirect(url_for("ver_carrito"))

    if accion == "aumentar":
        if cantidad >= 99:
            abort(400, description="Máximo 99 unidades.")

        try:
            aceptada = reservar_producto(
                cliente, productos, reservas, id, reserva_id, cantidad=1
            )
        except ValueError:
            sincronizar_carrito()
            flash("La reserva venció. Revisa tu carrito.", "warning")
            return redirect(url_for("ver_carrito"))

        if not aceptada:
            flash("Existencias insuficientes: no hay más unidades disponibles de este producto.", "warning")
            return redirect(url_for("ver_carrito"))

        carrito[id] = cantidad + 1

    elif accion == "disminuir":
        liberada = reducir_reserva(
            cliente, productos, reservas, id, reserva_id, cantidad=1
        )

        if not liberada:
            abort(400, description="No se pudo reducir la reserva.")

        if cantidad == 1:
            carrito.pop(id, None)
        else:
            carrito[id] = cantidad - 1

    elif accion == "eliminar":
        cancelada = cancelar_reserva(
            cliente, productos, reservas, id, reserva_id
        )

        if not cancelada:
            abort(400, description="No se pudo cancelar la reserva.")

        carrito.pop(id, None)

    session["carrito"] = carrito

    return redirect(url_for("ver_carrito"))






@app.route("/carrito/vaciar", methods=["POST"])
def vaciar_carrito():
    carrito = session.get("carrito", {})
    reserva_id = session.get("reserva_id")

    if reserva_id:
        # Liberar las reservas de este visitante
        reservas_cliente = list(reservas.find({
            "reserva_id": reserva_id,
            "estado": "activa"
        }))

        for reserva in reservas_cliente:
            cancelar_reserva(
                cliente,
                productos,
                reservas,
                str(reserva["producto_id"]),
                reserva_id
            )

    # Vaciar la sesión solo después de liberar las reservas
    session.pop("carrito", None)

    return redirect(url_for("ver_carrito"))



# Mostrar el carrito de compras
@app.route("/carrito")
def ver_carrito():
    anterior = session.get("carrito", {})
    carrito = sincronizar_carrito()
    if anterior != carrito:
        flash("El carrito se actualizó según tus reservas vigentes.", "warning")


    # Liberar las reservas vencidas antes de mostrar el carrito
    liberar_reservas_vencidas(cliente, productos, reservas)

    reserva_id = session.get("reserva_id")
    carrito_actualizado = {}
    vencimientos = {}

    if reserva_id and isinstance(carrito, dict):
        ahora = datetime.now(timezone.utc)

        for id_producto, cantidad in carrito.items():
            if not ObjectId.is_valid(id_producto):
                continue

            reserva = reservas.find_one({
                "reserva_id": reserva_id,
                "producto_id": ObjectId(id_producto),
                "estado": "activa",
                "vence_en": {"$gt": ahora}
            })

            if (
                reserva
                and type(cantidad) is int
                and 1 <= cantidad <= 99
                and reserva.get("cantidad") == cantidad
            ):
                # Guardar la fecha de vencimiento de cada reserva
                if "vencimientos" not in locals():
                    vencimientos = {}
                    vencimientos[id_producto] = reserva["vence_en"]

                carrito_actualizado[id_producto] = cantidad
                vencimientos[id_producto] = reserva["vence_en"]

    # Sincronizar el carrito con las reservas vigentes
    carrito = carrito_actualizado
    session["carrito"] = carrito



    productos_carrito = []
    total_centavos = 0

    for id_producto, cantidad in carrito.items():
        try:
            cantidad = int(cantidad)

            if cantidad < 1 or cantidad > 99:
                continue

            producto = productos.find_one({
                "_id": ObjectId(id_producto)
            })



            if not producto:
                continue

            precio = producto.get("precio_centavos")

            if (
                producto.get("estado") != "Disponible"
                or not isinstance(precio, int)
                or precio <= 0
            ):
                continue

            subtotal = precio * cantidad
            total_centavos += subtotal

            productos_carrito.append({
                "id": str(producto["_id"]),
                "nombre": producto["nombre"],
                "cantidad": cantidad,
                "precio_centavos": precio,
                "subtotal_centavos": subtotal,
                "imagen": producto.get("imagen"),
                "adicionales": max(0, min(99-cantidad, producto.get("existencias", 0)-producto.get("reservadas", 0)))
            })

        except (ValueError, TypeError):
            continue

      
    return render_template(
        "carrito.html",
        productos_carrito=productos_carrito,
        total_centavos=total_centavos,
        envio_info=resumen_envio(total_centavos),
        vencimientos={
            id_producto: fecha.isoformat()
            for id_producto, fecha in vencimientos.items()
        }
    )


    




def cliente_actual():
    identificador = session.get("cliente_id")
    if not identificador or not ObjectId.is_valid(identificador):
        return None
    return cuentas_clientes.find_one({"_id": ObjectId(identificador)}, {"password_hash": 0})

def cliente_requerido(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not cliente_actual():
            return redirect(url_for("login_cliente", destino="checkout" if request.endpoint in ("checkout", "finalizar_pedido") else "mis_pedidos" if request.endpoint == "mis_pedidos" else "perfil_cliente"))
        return fn(*args, **kwargs)
    return wrapper

def datos_cliente_validos(nombre, telefono):
    return 1 <= len(nombre) <= 100 and bool(re.fullmatch(r"\+?[0-9 ()-]{10,20}", telefono)) and 10 <= len(re.sub(r"\D", "", telefono)) <= 15

def destino_cliente():
    destino = request.values.get("destino", "inicio")
    return destino if destino in ("checkout", "mis_pedidos", "perfil_cliente", "inicio") else "inicio"

@app.route("/cuenta/registro", methods=["GET", "POST"])
def registro_cliente():
    error = ""
    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        correo = request.form.get("correo", "").strip().lower()
        telefono = request.form.get("telefono", "").strip()
        direccion = request.form.get("direccion", "").strip()
        clave = request.form.get("password", "")
        if not datos_cliente_validos(nombre, telefono) or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", correo) or len(correo)>254 or not 1 <= len(direccion)<=300 or not 8<=len(clave)<=128 or clave != request.form.get("confirmacion"):
            error = ("Escribe un nombre válido (1 a 100 caracteres)." if not 1 <= len(nombre) <= 100 else "Introduce un teléfono válido." if not datos_cliente_validos(nombre, telefono) else "Introduce un correo válido." if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", correo) or len(correo)>254 else "Introduce una dirección de hasta 300 caracteres." if not 1 <= len(direccion)<=300 else "La contraseña debe tener entre 8 y 128 caracteres." if not 8<=len(clave)<=128 else "Las contraseñas no coinciden.")
        else:
            cuentas_clientes.create_index("correo", unique=True)
            try:
                resultado = cuentas_clientes.insert_one({"nombre":nombre,"correo":correo,"telefono":telefono,"password_hash":generate_password_hash(clave),"direcciones":[{"id":uuid.uuid4().hex,"etiqueta":"Casa","direccion":direccion}],"fecha_registro":datetime.now(timezone.utc)})
                session["cliente_id"] = str(resultado.inserted_id)
                session["mostrar_bienvenida"] = True
                session.pop("mis_pedidos", None)
                session.pop("_csrf_token", None)
                return redirect(url_for(destino_cliente()))
            except DuplicateKeyError:
                error = "Ese correo ya está registrado."
    return render_template("cuenta_cliente.html", registro=True, error=error, destino=destino_cliente())

@app.route("/cuenta/login", methods=["GET", "POST"])
def login_cliente():
    error = ""
    if request.method == "POST":
        correo = request.form.get("correo", "").strip().lower()
        clave = request.form.get("password", "")
        cuenta = cuentas_clientes.find_one({"correo":correo}) if len(correo)<=254 else None
        if cuenta and len(clave)<=128 and check_password_hash(cuenta["password_hash"], clave):
            session["cliente_id"] = str(cuenta["_id"])
            session["mostrar_bienvenida"] = True
            session.pop("mis_pedidos", None)
            session.pop("_csrf_token", None)
            return redirect(url_for(destino_cliente()))
        error = "Completa el correo y la contraseña." if not correo or not clave else "Correo o contraseña incorrectos. Verifica tus datos y vuelve a intentarlo."
    return render_template("cuenta_cliente.html", registro=False, error=error, destino=destino_cliente())

@app.post("/cuenta/logout")
def logout_cliente():
    reserva_id = session.get("reserva_id")
    try:
        if reserva_id:
            for r in reservas.find({"reserva_id": reserva_id, "estado": "activa"}):
                cancelar_reserva(cliente, productos, reservas, str(r["producto_id"]), reserva_id)
    finally:
        session.clear()
    return redirect(url_for("login_cliente"))

@app.route("/cuenta/perfil", methods=["GET", "POST"])
@cliente_requerido
def perfil_cliente():
    cuenta = cliente_actual()
    error = ""
    if request.method == "POST":
        accion = request.form.get("accion")
        if accion == "perfil":
            nombre = request.form.get("nombre", "").strip()
            telefono = request.form.get("telefono", "").strip()
            if not datos_cliente_validos(nombre, telefono):
                error = "Revisa el nombre y teléfono."
            else:
                cuentas_clientes.update_one({"_id":cuenta["_id"]},{"$set":{"nombre":nombre,"telefono":telefono}})
        elif accion in ("agregar", "editar", "eliminar", "principal"):
            direcciones = cuenta.get("direcciones", [])
            identificador = request.form.get("id", "")
            etiqueta = request.form.get("etiqueta", "").strip()
            direccion = request.form.get("direccion", "").strip()
            if accion in ("agregar", "editar") and not (1<=len(etiqueta)<=40 and 1<=len(direccion)<=300):
                error = "Revisa la dirección y su etiqueta."
            elif accion == "agregar" and len(direcciones)<10:
                direcciones.append({"id":uuid.uuid4().hex,"etiqueta":etiqueta,"direccion":direccion})
            elif accion == "editar":
                direcciones = [dict(d, etiqueta=etiqueta,direccion=direccion) if d["id"]==identificador else d for d in direcciones]
            elif accion == "eliminar":
                direcciones = [d for d in direcciones if d["id"]!=identificador]
            elif accion == "principal":
                direcciones.sort(key=lambda d:d["id"]!=identificador)
            else:
                error = "Máximo 10 direcciones."
            if not error:
                cuentas_clientes.update_one({"_id":cuenta["_id"]},{"$set":{"direcciones":direcciones}})
        if not error:
            return redirect(url_for("perfil_cliente", destino=destino_cliente()))
    filtro = {"cliente_id": cuenta["_id"]}
    estadisticas = {"total": pedidos.count_documents(filtro), "tienda": pedidos.count_documents({**filtro, "modalidad": "tienda"}), "domicilio": pedidos.count_documents({**filtro, "modalidad": "domicilio"})}
    return render_template("perfil_cliente.html", cuenta=cliente_actual(), error=error, destino=destino_cliente(), estadisticas=estadisticas)


@app.route("/checkout", methods=["GET"])
@cliente_requerido
def checkout():
    # Liberar las reservas que ya vencieron
    liberar_reservas_vencidas(cliente, productos, reservas)

    carrito = session.get("carrito", {})
    reserva_id = session.get("reserva_id")

    if not isinstance(carrito, dict) or not carrito or not reserva_id:
        return redirect(url_for("ver_carrito"))

    ahora = datetime.now(timezone.utc)
    vencimientos = {}

    for id_producto, cantidad in carrito.items():
        if not ObjectId.is_valid(id_producto):
            return redirect(url_for("ver_carrito"))

        reserva = reservas.find_one({
            "reserva_id": reserva_id,
            "producto_id": ObjectId(id_producto),
            "estado": "activa",
            "vence_en": {"$gt": ahora}
        })

        if (
            reserva is None
            or type(cantidad) is not int
            or reserva.get("cantidad") != cantidad
        ):
            return redirect(url_for("ver_carrito"))

        vencimientos[id_producto] = reserva["vence_en"]

    subtotal = sum((productos.find_one({"_id": ObjectId(pid)}) or {}).get("precio_centavos", 0) * cantidad for pid, cantidad in carrito.items())
    return render_template(
        "checkout.html",
        envio_info=resumen_envio(subtotal),
        hoy=datetime.now(ZoneInfo("America/Cancun")).date().isoformat(),
        cuenta=cliente_actual(),
        modalidad=session.get("modalidad", "tienda"),
        vencimientos={
            id_producto: fecha.isoformat()
            for id_producto, fecha in vencimientos.items()
            }
        )



# Guardar el pedido del cliente
@app.route("/checkout/finalizar", methods=["POST"])
@cliente_requerido
def finalizar_pedido():
    from datetime import datetime, timezone
    import re

    carrito = session.get("carrito", {})

    if not isinstance(carrito, dict) or not carrito:
        return redirect(url_for("ver_carrito"))

    # Datos del formulario
    nombre = request.form.get("nombre", "").strip()
    telefono = request.form.get("telefono", "").strip()
    modalidad = request.form.get("modalidad", "")
    if modalidad not in ("tienda", "domicilio"):
        abort(400, description="Selecciona cómo recibir tu pedido.")
    session["modalidad"] = modalidad
    direccion = request.form.get("direccion", "").strip() if modalidad == "domicilio" else ""
    fecha_entrega = request.form.get("fecha_entrega", "").strip()
    observaciones = request.form.get("observaciones", "").strip()

    # Validar datos del cliente
    if not (
        1 <= len(nombre) <= 100
        and (modalidad == "tienda" or 1 <= len(direccion) <= 300)
        and len(observaciones) <= 500
        and re.fullmatch(r"\+?[0-9\s()-]{10,20}", telefono)
    ):
        abort(400, description="Revisa los datos del cliente.")

    try:
        fecha_solicitada = datetime.strptime(
            fecha_entrega, "%Y-%m-%d"
        ).date()
    except ValueError:
        abort(400, description="Fecha de entrega no válida.")

    if fecha_solicitada < datetime.now(ZoneInfo("America/Cancun")).date():
        abort(400, description="La fecha no puede ser anterior a hoy.")

    # Preparar los productos del pedido
    detalle = []
    total_centavos = 0

    for id_producto, cantidad in carrito.items():
        try:
            cantidad = int(cantidad)
            identificador = ObjectId(id_producto)
        except (ValueError, TypeError):
            abort(400, description="Producto o cantidad no válida.")

        if not 1 <= cantidad <= 99:
            abort(400, description="Cantidad no válida.")

        producto = productos.find_one({"_id": identificador})

        if not producto:
            abort(400, description="Un producto ya no existe.")

        precio = producto.get("precio_centavos")

        if (
            producto.get("estado") != "Disponible"
            or type(precio) is not int
            or precio <= 0
        ):
            abort(400, description="Un producto ya no está disponible.")

        subtotal = precio * cantidad
        total_centavos += subtotal

        detalle.append({
            "producto_id": str(producto["_id"]),
            "nombre": producto["nombre"],
            "cantidad": cantidad,
            "precio_centavos": precio,
            "subtotal_centavos": subtotal
        })

    if not detalle:
        return redirect(url_for("ver_carrito"))


    # Crear un código privado para consultar el pedido
    token_pedido = secrets.token_urlsafe(32)


    # Documento que se guardará en MongoDB
    nuevo_pedido = {
        "cliente_id": cliente_actual()["_id"],
        "token_confirmacion": token_pedido,
        "qr_token": secrets.token_urlsafe(32),
        "folio": "GA-" + secrets.token_hex(10).upper(),
        "pase_estado": "ACTIVO",
        "pase_vence": (datetime.combine(fecha_solicitada + timedelta(days=1), datetime.min.time(), tzinfo=ZoneInfo("America/Cancun"))).astimezone(timezone.utc),
        "nombre": nombre,
        "telefono": telefono,
        "direccion": direccion,
        "fecha_entrega": fecha_entrega,
        "observaciones": observaciones,
        "productos": detalle,
        "subtotal_centavos": total_centavos,
        "modalidad": modalidad,
        "envio_centavos": (envio_info := resumen_envio(total_centavos))["envio"],
        "total_centavos": envio_info["total"],
        "estado": "Pendiente",
        "seguimiento_estado": "recibido",

        "mensaje_admin": "",
        "fecha_actualizacion": None,

        "fecha_registro": datetime.now(timezone.utc)

    }


    # Confirmar el pedido y descontar las existencias
    # mediante una transacción de MongoDB
    liberar_reservas_vencidas(cliente, productos, reservas)

    reserva_id = session.get("reserva_id")

    try:
        pedido_id = confirmar_pedido_con_reservas(
            cliente,
            productos,
            reservas,
            pedidos,
            reserva_id,
            carrito,
            nuevo_pedido
        )
    except ReservaNoDisponible as error:
        abort(400, description=str(error))


    # Guardar una referencia privada al pedido en la sesión
    mis_pedidos = session.get("mis_pedidos", [])

    mis_pedidos.append({
        "id": str(pedido_id),
        "token": token_pedido
        })

    session["mis_pedidos"] = mis_pedidos[-30:]
    session.modified = True


    # Vaciar el carrito después de guardar el pedido
    session.pop("carrito", None)
    session.pop("modalidad", None)
    session.pop("reserva_id", None)

    return redirect(
        url_for(
            "pedido_confirmado",
            id=str(pedido_id),
            token=token_pedido
        )
    )





# Confirmación privada del pedido
@app.route("/pedido/confirmado/<id>/<token>")
def pedido_confirmado(id, token):
    try:
        identificador = ObjectId(id)
    except (InvalidId, ValueError, TypeError):
        abort(404, description="Pedido no encontrado.")

    # Buscar el pedido y verificar su código privado
    pedido = pedidos.find_one({
        "_id": identificador,
        "token_confirmacion": token
    })

    if not pedido or pedido.get("cliente_id") != cliente_actual()["_id"]:
        abort(404, description="Pedido no encontrado.")

    pedido = actualizar_vencimiento(pedido)
    qr_inline = None
    if pedido.get("pase_estado") == "ACTIVO" and pedido.get("qr_token") and pedido.get("estado") not in ("Rechazado", "Cancelado", "Entregado"):
        buffer = io.BytesIO()
        qrcode.make("GA:" + pedido["qr_token"]).save(buffer, format="PNG")
        qr_inline = base64.b64encode(buffer.getvalue()).decode("ascii")
    # Preparar mensaje para WhatsApp
    lineas_productos = []

    for producto in pedido["productos"]:
        nombre = producto["nombre"]
        cantidad = producto["cantidad"]
        subtotal = producto["subtotal_centavos"] / 100

        lineas_productos.append(
            f"- {nombre} x{cantidad}: ${subtotal:.2f} MXN"
        )

    productos_texto = "\n".join(lineas_productos)
    total = pedido["total_centavos"] / 100

    mensaje_whatsapp = (
        "Hola, G&A Sweet Dreams! 🧁💗\n"
        "Quiero consultar mi pedido.\n\n"
        f"Pedido: {pedido['_id']}\n"
        f"Cliente: {pedido['nombre']}\n"
        f"Fecha solicitada: {pedido['fecha_entrega']}\n\n"
        f"Productos:\n{productos_texto}\n\n"
        f"Total: ${total:.2f} MXN\n\n"
        "Muchas gracias."
    )

    enlace_whatsapp = (
        f"https://wa.me/{WHATSAPP_NEGOCIO}"
        f"?text={quote(mensaje_whatsapp)}"
    )

    return render_template(
        "pedido_confirmado.html",
        pedido=pedido,
        enlace_whatsapp=enlace_whatsapp, qr_inline=qr_inline
    )



def actualizar_vencimiento(pedido):
    if pedido.get("pase_estado") == "ACTIVO" and isinstance(pedido.get("pase_vence"), datetime) and pedido["pase_vence"] <= datetime.now(timezone.utc):
        pedidos.update_one({"_id": pedido["_id"], "pase_estado": "ACTIVO"}, {"$set": {"pase_estado": "VENCIDO"}})
        return pedidos.find_one({"_id": pedido["_id"]})
    return pedido

@app.route("/pedido/qr/<id>/<token>")
def qr_pedido(id, token):
    try:
        pedido = pedidos.find_one({"_id": ObjectId(id), "token_confirmacion": token})
    except (InvalidId, TypeError):
        abort(404)
    if not pedido or pedido.get("cliente_id") != cliente_actual()["_id"] or actualizar_vencimiento(pedido).get("pase_estado") != "ACTIVO":
        abort(404)
    imagen = qrcode.make("GA:" + pedido["qr_token"])
    buffer = io.BytesIO()
    imagen.save(buffer, format="PNG")
    buffer.seek(0)
    respuesta = send_file(buffer, mimetype="image/png", max_age=0)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta

def panel_operativo():
    e = empleado_actual()
    if not e: abort(403)
    eid = str(e['_id'])
    modo = 'tienda' if e['puesto']=='cajero' else 'domicilio'
    activo = e.get('jornada_estado')=='trabajando'
    filtro = {'modalidad':modo,'estado':'Aceptado'}
    propios = list(pedidos.find(dict(filtro, asignado_id=eid))) if activo else []
    disponibles = list(pedidos.find({'modalidad':modo,'asignado_id':None,'estado':{'$in':['Pendiente','Aceptado']}}).sort('fecha_registro',1)) if activo else []
    return render_template('operativo.html', empleado=e, activo=activo, propios=propios, disponibles=disponibles, modo=modo, catalogo=list(productos.find({'estado':'Disponible'}).sort('nombre',1)) if activo and modo=='tienda' else [])

@app.get('/empleado/pedido/<id>')
def detalle_operativo(id):
    e=empleado_actual()
    if session.get('rol')!='empleado' or not e or e.get('jornada_estado')!='trabajando': abort(403, description='Debes iniciar sesión como empleado y tener una jornada activa.')
    if not ObjectId.is_valid(id): abort(404)
    modo='tienda' if e['puesto']=='cajero' else 'domicilio'
    p=pedidos.find_one({'_id':ObjectId(id),'modalidad':modo,'estado':'Aceptado','asignado_id':str(e['_id'])})
    if not p: abort(404)
    return render_template('detalle_operativo.html',p=p,modo=modo,empleado=e,catalogo=list(productos.find({'estado':'Disponible'}).sort('nombre',1)) if modo=='tienda' else [])

@app.get('/empleado/pedido/<id>/entrega')
def entrega_operativa(id):
    e=empleado_actual()
    if session.get('rol')!='empleado' or not e or e.get('jornada_estado')!='trabajando': abort(403)
    if not ObjectId.is_valid(id): abort(404)
    modo='tienda' if e['puesto']=='cajero' else 'domicilio'
    p=pedidos.find_one({'_id':ObjectId(id),'modalidad':modo,'estado':'Aceptado','asignado_id':str(e['_id']),'seguimiento_estado':'listo' if modo=='tienda' else 'domicilio'})
    if not p: abort(404)
    p=actualizar_vencimiento(p)
    if p.get('pase_estado')!='ACTIVO':
        flash('Código inválido. El pase no está activo.','warning')
        return redirect(url_for('detalle_operativo',id=id))
    return render_template('empleado.html',pedido=p,p=p,modo=modo,validado=False)

@app.post('/empleado/operacion/<id>')
def operacion_empleado(id):
    e = empleado_actual()
    if session.get('rol')!='empleado' or not e or e.get('jornada_estado')!='trabajando': abort(403, description='Debes iniciar sesión como empleado y tener una jornada activa.')
    if not ObjectId.is_valid(id): abort(404)
    eid = str(e['_id']); modo = 'tienda' if e['puesto']=='cajero' else 'domicilio'
    accion = request.form.get('accion'); ahora = datetime.now(timezone.utc)
    def operar(tx):
        # Escribir en la cuenta serializa la operación con los cambios de jornada.
        if not empleados.update_one({'_id':e['_id'],'activo':True,'version':e['version'],'jornada_estado':'trabajando'},{'$inc':{'operaciones_version':1}},session=tx).matched_count: raise ValueError('Jornada no activa.')
        f={'_id':ObjectId(id),'modalidad':modo,'estado':'Aceptado'}
        pedido=pedidos.find_one(f,session=tx)
        if not pedido: raise ValueError('Pedido no disponible.')
        paso=pedido.get('seguimiento_estado'); cambios={'fecha_actualizacion':ahora}
        if accion=='tomar':
            if pedido.get('asignado_id') or paso not in (['aceptado','preparando','listo'] if modo=='tienda' else ['listo']): raise ValueError('Pedido no disponible para asignación.')
            cambios.update(asignado_id=eid,asignado_nombre=e['nombre'])
            if modo=='domicilio': cambios.update(seguimiento_estado='asignado',repartidor_nombre=e['nombre'])
        else:
            if pedido.get('asignado_id')!=eid: raise ValueError('Pedido asignado a otra persona.')
            if accion=='cancelar':
                motivo=request.form.get('motivo','').strip()
                if not motivo or len(motivo)>500 or pedido.get('pago') or pedido.get('inventario_restaurado') or pedido.get('pase_estado')=='UTILIZADO': raise ValueError('Escribe un motivo de cancelación de hasta 500 caracteres; no se pueden cancelar pedidos pagados o ya cancelados.')
                for item in pedido['productos']:
                    if type(item['cantidad']) is not int or item['cantidad']<=0: raise ValueError('Cantidad inválida.')
                    if not productos.update_one({'_id':ObjectId(item['producto_id'])},{'$inc':{'existencias':item['cantidad']}},session=tx).matched_count: raise ValueError('Producto eliminado; consulta al administrador.')
                cambios.update(estado='Cancelado',seguimiento_estado='cancelado',pase_estado='CANCELADO',inventario_restaurado=True,fecha_restauracion=ahora,mensaje_admin=motivo)
                pedidos.update_one(f,{'$set':cambios,'$push':{'historial_operaciones':{'accion':accion,'responsable':e['nombre'],'empleado_id':eid,'fecha':ahora,'motivo':motivo}}},session=tx)
                return
            if accion=='editar':
                if modo!='tienda' or paso not in ('aceptado','preparando','listo') or pedido.get('pago') or pedido.get('pase_estado')!='ACTIVO': raise ValueError('Pedido no editable.')
                pid=request.form.get('producto_id',''); cantidad=request.form.get('cantidad','')
                if not ObjectId.is_valid(pid) or not cantidad.isdecimal() or len(cantidad)>3: raise ValueError('Cantidad inválida.')
                cantidad=int(cantidad); detalle=pedido['productos']; anterior=next((i for i in detalle if i['producto_id']==pid),None); delta=cantidad-(anterior['cantidad'] if anterior else 0)
                prod=productos.find_one({'_id':ObjectId(pid)},session=tx)
                if not prod or (delta>0 and (prod.get('estado')!='Disponible' or prod.get('existencias',0)-prod.get('reservadas',0)<delta)): raise ValueError('Existencias insuficientes.')
                if not anterior and not cantidad: raise ValueError('Selecciona una cantidad positiva.')
                nuevo=[i for i in detalle if i['producto_id']!=pid]
                if cantidad:
                    precio=anterior['precio_centavos'] if anterior else prod['precio_centavos']
                    nuevo.append(dict(producto_id=pid,nombre=anterior['nombre'] if anterior else prod['nombre'],cantidad=cantidad,precio_centavos=precio,subtotal_centavos=precio*cantidad))
                if not nuevo: raise ValueError('El pedido debe conservar un producto; utiliza cancelar.')
                productos.update_one({'_id':ObjectId(pid)},{'$inc':{'existencias':-delta}},session=tx)
                subtotal=sum(i['subtotal_centavos'] for i in nuevo)
                cambios.update(productos=nuevo,subtotal_centavos=subtotal,total_centavos=subtotal+pedido.get('envio_centavos',0),seguimiento_estado='preparando')
                pedidos.update_one(f,{'$set':cambios,'$push':{'historial_operaciones':{'accion':accion,'responsable':e['nombre'],'empleado_id':eid,'fecha':ahora,'producto_id':pid,'cantidad':cantidad}}},session=tx)
                return
            trans={'preparar':('aceptado','preparando'),'listo':('preparando','listo')} if modo=='tienda' else {'recolectar':('asignado','recolectado'),'salir':('recolectado','en_camino'),'llegar':('en_camino','domicilio')}
            if accion not in trans or paso!=trans[accion][0]: raise ValueError('Transición no permitida.')
            cambios['seguimiento_estado']=trans[accion][1]
        pedidos.update_one(f,{'$set':cambios,'$push':{'historial_operaciones':{'accion':accion,'responsable':e['nombre'],'empleado_id':eid,'fecha':ahora}}},session=tx)
    try:
        with cliente.start_session() as tx: tx.with_transaction(operar)
        flash('Operación registrada.','success')
    except (ValueError,PyMongoError) as exc: flash(str(exc) if isinstance(exc,ValueError) else 'No se confirmó la operación. Verifica el estado.','warning')
    if pedidos.find_one({'_id':ObjectId(id),'estado':'Aceptado','asignado_id':eid,'modalidad':modo}):
        return redirect(url_for('detalle_operativo',id=id))
    return redirect(url_for('panel_empleado' if modo=='tienda' else 'portal_reparto'))

@app.post('/empleado/consultar')
def consultar_pase():
    e=empleado_actual()
    if session.get('rol')!='empleado' or not e or e.get('jornada_estado')!='trabajando': abort(403, description='Debes iniciar tu jornada para escanear.')
    codigo=request.form.get('codigo','').strip()
    es_folio=bool(re.fullmatch(r'GA-[0-9A-Fa-f]{20}',codigo,re.IGNORECASE))
    if codigo[:3].upper()=='GA:': codigo=codigo[3:].strip()
    if es_folio: codigo=codigo.upper()
    modo='tienda' if e['puesto']=='cajero' else 'domicilio'; eid=str(e['_id'])
    destino=url_for('panel_empleado' if modo=='tienda' else 'portal_reparto')
    esperado=request.form.get('pedido_id','')
    if ObjectId.is_valid(esperado): destino=url_for('entrega_operativa' if request.form.get('finalizar')=='1' else 'detalle_operativo',id=esperado)
    def error(m):
        flash(m,'warning'); return redirect(destino)
    if not es_folio and not re.fullmatch(r'[A-Za-z0-9_-]{43}',codigo): return error('Código QR inválido. Escanea el pase del pedido, no el QR de un producto.')
    ahora=datetime.now(timezone.utc)
    def identificar(tx):
        if not empleados.update_one({'_id':e['_id'],'activo':True,'version':e['version'],'jornada_estado':'trabajando'},{'$inc':{'operaciones_version':1}},session=tx).matched_count: raise ValueError('Jornada no activa.')
        p=pedidos.find_one({'folio':codigo} if es_folio else {'qr_token':codigo},session=tx)
        if not p: raise ValueError('Código inválido. QR o folio inexistente.')
        if p.get('estado')=='Entregado' or p.get('pase_estado')=='UTILIZADO': raise ValueError('Código inválido. Este pedido ya fue entregado; su QR y folio no pueden reutilizarse.')
        if p.get('modalidad')!=modo: raise ValueError('Modalidad incorrecta: este pedido corresponde a '+('Delivery.' if modo=='tienda' else 'Pick Up.'))
        if esperado and str(p['_id'])!=esperado: raise ValueError('El QR corresponde a otro pedido.')
        if p.get('estado')=='Rechazado': raise ValueError('Código inválido. Este pedido fue rechazado.')
        estado=p.get('pase_estado')
        if estado!='ACTIVO': raise ValueError({'UTILIZADO':'Este QR ya fue utilizado.','VENCIDO':'Código inválido. El pase digital ha vencido.','CANCELADO':'Código inválido. Este pedido fue cancelado.'}.get(estado,'Pase no válido.'))
        if not p.get('pase_vence') or p['pase_vence']<=ahora: raise ValueError('Código inválido. El pase digital ha vencido.')
        if p.get('estado')!='Aceptado': raise ValueError('El pedido todavía requiere aceptación de administración.')
        if p.get('asignado_id') and p['asignado_id']!=eid: raise ValueError('Otro empleado está atendiendo este pedido.')
        if not p.get('asignado_id'):
            if p.get('seguimiento_estado') not in (['aceptado','preparando','listo'] if modo=='tienda' else ['listo']): raise ValueError('El pedido todavía no está disponible para tu puesto.')
            cambios={'asignado_id':eid,'asignado_nombre':e['nombre'],'fecha_actualizacion':ahora}
            if modo=='domicilio': cambios.update(seguimiento_estado='asignado',repartidor_nombre=e['nombre'])
            pedidos.update_one({'_id':p['_id'],'asignado_id':None},{'$set':cambios,'$push':{'historial_operaciones':{'accion':'tomar','responsable':e['nombre'],'empleado_id':eid,'fecha':ahora}}},session=tx)
            p.update(cambios)
        return p
    try:
        with cliente.start_session() as tx: pedido=tx.with_transaction(identificar)
    except ValueError as exc: return error(str(exc))
    except PyMongoError: return error('No se pudo validar el QR. Intenta nuevamente.')
    if esperado and not es_folio and request.form.get('finalizar')=='1' and pedido.get('seguimiento_estado')==('listo' if modo=='tienda' else 'domicilio'):
        return render_template('empleado.html',pedido=pedido,modo=modo,validado=True)
    if es_folio and esperado and request.form.get('finalizar')=='1':
        return error('El folio no autoriza la entrega. Escanea el QR o introduce su código privado.')
    if es_folio:
        flash('Pedido localizado por folio. Para cobrar y entregar, valida el QR o su código privado.','info')
        return redirect(url_for('detalle_operativo',id=pedido['_id']))
    flash('QR válido. Pedido identificado correctamente.','success')
    return redirect(url_for('detalle_operativo',id=pedido['_id']))

@app.post('/empleado/entregar')
def entregar_pase():
    e=empleado_actual()
    if not e or e.get('jornada_estado')!='trabajando': abort(403, description='Debes iniciar tu jornada para realizar esta operación.')
    modo='tienda' if e['puesto']=='cajero' else 'domicilio'; eid=str(e['_id']); ahora=datetime.now(timezone.utc)
    f={'qr_token':request.form.get('codigo',''),'modalidad':modo,'asignado_id':eid,'estado':'Aceptado','pase_estado':'ACTIVO','pase_vence':{'$gt':ahora},'seguimiento_estado':'listo' if modo=='tienda' else 'domicilio'}
    def cobrar(tx):
        if not empleados.update_one({'_id':e['_id'],'activo':True,'version':e['version'],'jornada_estado':'trabajando'},{'$inc':{'operaciones_version':1}},session=tx).matched_count: raise ValueError('Jornada no activa.')
        p=pedidos.find_one(f,session=tx)
        if not p: raise ValueError('Código inválido. Pedido no habilitado o QR ya utilizado.')
        total=p['total_centavos']; metodo=request.form.get('metodo')
        if metodo=='tarjeta': recibido=total
        elif metodo=='efectivo':
            try:
                m=Decimal(request.form.get('monto',''))*100
                if not m.is_finite() or m!=m.to_integral_value() or not total<=m<=100000000: raise ValueError()
                recibido=int(m)
            except (InvalidOperation,ValueError): raise ValueError('Efectivo inválido o insuficiente.')
        else: raise ValueError('Método inválido.')
        pedidos.update_one(f,{'$set':{'estado':'Entregado','seguimiento_estado':'entregado','pase_estado':'UTILIZADO','fecha_validacion':ahora,'fecha_actualizacion':ahora,'pago':{'metodo':metodo,'total_centavos':total,'recibido_centavos':recibido,'cambio_centavos':recibido-total,'empleado':e['nombre'],'empleado_id':eid,'fecha':ahora}},'$push':{'historial_operaciones':{'accion':'entregar','responsable':e['nombre'],'empleado_id':eid,'fecha':ahora}}},session=tx)
    try:
        with cliente.start_session() as tx: tx.with_transaction(cobrar)
        flash('Pago y entrega registrados.','success')
    except (ValueError,PyMongoError) as exc: flash(str(exc) if isinstance(exc,ValueError) else 'No se confirmó el pago. Verifica antes de reintentar.','warning')
    return redirect(url_for('panel_empleado' if modo=='tienda' else 'portal_reparto'))

@app.after_request
def proteger_pases(respuesta):
    if request.path.startswith(("/pedido/", "/empleado")):
        respuesta.headers["Cache-Control"] = "no-store"
        respuesta.headers["Referrer-Policy"] = "no-referrer"
    return respuesta

# Consultar los pedidos del cliente
@app.route("/mis-pedidos")
@cliente_requerido
def mis_pedidos():
    lista_pedidos = list(pedidos.find({"cliente_id": cliente_actual()["_id"]}).sort("fecha_registro", -1))

    return render_template(
        "mis_pedidos.html",
        lista_pedidos=lista_pedidos
    )




# Fragmento privado para actualizar el seguimiento sin recargar la página.
@app.route("/mis-pedidos/seguimiento")
@cliente_requerido
def seguimiento_cliente():
    lista = list(pedidos.find({"cliente_id": cliente_actual()["_id"]}).sort("fecha_registro", -1))
    respuesta = app.make_response(render_template("pedidos_tarjetas.html", lista_pedidos=lista))
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


PERIODOS_BUSINESS = {"dia":"Día", "semana":"Semana", "quincena":"Quincena", "mes":"Mes", "anio":"Año"}

def periodo_business():
    periodo = request.args.get("periodo", "dia")
    if periodo not in PERIODOS_BUSINESS: periodo = "dia"
    hoy = datetime.now(ZoneInfo("America/Cancun")).replace(hour=0, minute=0, second=0, microsecond=0)
    mes = hoy.replace(day=1)
    siguiente = (mes.replace(day=28)+timedelta(days=4)).replace(day=1)
    if periodo == "dia": inicio, fin = hoy, hoy+timedelta(days=1)
    elif periodo == "semana": inicio = hoy-timedelta(days=hoy.weekday()); fin = inicio+timedelta(days=7)
    elif periodo == "quincena": inicio, fin = (mes, mes.replace(day=16)) if hoy.day <= 15 else (mes.replace(day=16), siguiente)
    elif periodo == "mes": inicio, fin = mes, siguiente
    else: inicio, fin = hoy.replace(month=1,day=1), hoy.replace(year=hoy.year+1,month=1,day=1)
    return periodo, inicio.astimezone(timezone.utc), fin.astimezone(timezone.utc)

def resumen_ventas(inicio, fin, individual=False):
    return list(pedidos.aggregate([{"$match":{"estado":"Entregado", "pago.fecha":{"$gte":inicio,"$lt":fin}, "pago.total_centavos":{"$type":"number"}}}, {"$group":{"_id":"$pago.empleado_id" if individual else None,"total":{"$sum":"$pago.total_centavos"},"cantidad":{"$sum":1}}}]))

def utc_fecha(v):
    return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)

def horas_jornada(eventos, inicio, fin):
    fin=min(fin,datetime.now(timezone.utc)); estado='fuera'; anterior=inicio; segundos={'trabajando':0,'descanso':0}; entradas=salidas=0
    for ev in sorted((x for x in eventos if isinstance(x.get('fecha'),datetime)),key=lambda x:utc_fecha(x['fecha'])):
        fecha=utc_fecha(ev['fecha'])
        if fecha>=fin: break
        if fecha>=inicio:
            if estado in segundos: segundos[estado]+=max(0,(fecha-anterior).total_seconds())
            anterior=fecha
            entradas+=ev.get('accion')=='iniciar'; salidas+=ev.get('accion')=='finalizar'
        estado={'iniciar':'trabajando','regresar':'trabajando','descanso':'descanso','finalizar':'fuera'}.get(ev.get('accion'),estado)
    if estado in segundos: segundos[estado]+=max(0,(fin-anterior).total_seconds())
    return dict(trabajo=round(segundos['trabajando']/3600,2),descanso=round(segundos['descanso']/3600,2),entradas=entradas,salidas=salidas)

@app.get('/business/clientes')
@administrador_requerido
def clientes_admin():
    q=request.args.get('q','').strip()[:100]; filtro={'$or':[{k:{'$regex':re.escape(q),'$options':'i'}} for k in ('nombre','correo','telefono')]} if q else {}
    pagina=max(1,request.args.get('pagina',1,type=int)); lista=list(cuentas_clientes.find(filtro,{'nombre':1,'correo':1,'telefono':1}).sort('nombre',1).skip((pagina-1)*50).limit(50))
    return render_template('clientes_admin.html',lista=lista,q=q,pagina=pagina,mas=cuentas_clientes.count_documents(filtro)>pagina*50)

@app.get('/business/clientes/<id>')
@administrador_requerido
def cliente_admin(id):
    if not ObjectId.is_valid(id): abort(404)
    c=cuentas_clientes.find_one({'_id':ObjectId(id)},{'password_hash':0})
    if not c: abort(404)
    lista=list(pedidos.find({'cliente_id':c['_id']},{'qr_token':0,'token_confirmacion':0}).sort('fecha_registro',-1))
    return render_template('cliente_admin.html',c=c,lista=lista,total=sum(p.get('pago',{}).get('total_centavos',0) for p in lista if p.get('estado')=='Entregado'))

@app.get('/business/reportes')
@administrador_requerido
def reportes_admin():
    periodo,inicio,fin=periodo_business(); rango={'$gte':inicio,'$lt':fin}
    ventas=list(pedidos.find({'estado':'Entregado','pago.fecha':rango},{'pago':1,'modalidad':1,'folio':1,'envio_centavos':1}))
    personal=list(empleados.find({}, {'password_hash':0})); filas=[]
    for e in personal:
        eid=str(e['_id']); propias=[p for p in ventas if p['pago'].get('empleado_id')==eid]
        cancelados=pedidos.count_documents({'estado':{'$in':['Cancelado','Rechazado']},'historial_operaciones':{'$elemMatch':{'empleado_id':eid,'accion':{'$in':['cancelar','rechazar']},'fecha':rango}}})
        filas.append(dict(nombre=e['nombre'],puesto=e['puesto'],estado=e.get('jornada_estado','fuera'),cantidad=len(propias),total=sum(p['pago'].get('total_centavos',0) for p in propias),cancelados=cancelados,**horas_jornada(e.get('jornada_historial',[]),inicio,fin)))
    total=sum(p['pago'].get('total_centavos',0) for p in ventas); efectivo=sum(p['pago'].get('total_centavos',0) for p in ventas if p['pago'].get('metodo')=='efectivo'); tarjeta=sum(p['pago'].get('total_centavos',0) for p in ventas if p['pago'].get('metodo')=='tarjeta')
    auditoria=list(pedidos.aggregate([{'$match':{'historial_operaciones.fecha':rango}},{'$unwind':'$historial_operaciones'},{'$match':{'historial_operaciones.fecha':rango}},{'$sort':{'historial_operaciones.fecha':-1}},{'$limit':100},{'$project':{'folio':1,'evento':'$historial_operaciones'}}]))
    if request.args.get('exportar')=='csv':
        import csv
        salida=io.StringIO(); w=csv.writer(salida); w.writerow(['Empleado','Puesto','Pedidos realizados','Ingresos MXN','Cancelados','Horas trabajadas','Horas descanso','Entradas','Salidas'])
        def seguro(v): return "'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@','\t','\r')) else v
        for f in filas: w.writerow([seguro(f['nombre']),f['puesto'],f['cantidad'],f['total']/100,f['cancelados'],f['trabajo'],f['descanso'],f['entradas'],f['salidas']])
        w.writerow(['TOTAL NEGOCIO','',len(ventas),total/100]); w.writerow(['Efectivo','','',efectivo/100]); w.writerow(['Tarjeta','','',tarjeta/100]); w.writerow(['Otros','','',(total-efectivo-tarjeta)/100]); return send_file(BytesIO(salida.getvalue().encode('utf-8-sig')),mimetype='text/csv',as_attachment=True,download_name='reporte-'+periodo+'.csv')
    return render_template('reportes_admin.html',periodo=periodo,periodos=PERIODOS_BUSINESS,filas=filas,total=total,efectivo=efectivo,tarjeta=tarjeta,cantidad=len(ventas),envios=sum(p.get('envio_centavos',0) for p in ventas),auditoria=auditoria)

@app.post('/business/pedidos/<id>/reasignar')
@administrador_requerido
def reasignar_pedido(id):
    destino=url_for('administrar_pedidos'); eid=request.form.get('empleado_id',''); motivo=request.form.get('motivo','').strip(); anterior=request.form.get('anterior','')
    if not ObjectId.is_valid(id) or (eid and not ObjectId.is_valid(eid)) or not 1<=len(motivo)<=500: flash('Selecciona un responsable válido y escribe el motivo.','warning'); return redirect(destino)
    ahora=datetime.now(timezone.utc)
    def operar(tx):
        p=pedidos.find_one({'_id':ObjectId(id),'estado':'Aceptado'},session=tx)
        if not p or p.get('pago') or p.get('pase_estado')!='ACTIVO' or (p.get('asignado_id') or '')!=anterior: raise ValueError('El pedido cambió o ya no está disponible.')
        modo=p.get('modalidad'); paso=p.get('seguimiento_estado'); puesto={'tienda':'cajero','domicilio':'repartidor'}.get(modo)
        if not puesto or paso not in (('aceptado','preparando','listo') if modo=='tienda' else ('listo','asignado')): raise ValueError('No se puede reasignar un pedido en tránsito o recolectado.')
        e=None
        if eid:
            e=empleados.find_one({'_id':ObjectId(eid),'activo':True,'puesto':puesto,'jornada_estado':'trabajando'},session=tx)
            if not e: raise ValueError('El empleado debe estar activo, en turno y tener el puesto correcto.')
            empleados.update_one({'_id':e['_id']},{'$inc':{'operaciones_version':1}},session=tx)
        cambios={'asignado_id':eid or None,'asignado_nombre':e['nombre'] if e else None,'fecha_actualizacion':ahora}
        if modo=='domicilio': cambios.update(seguimiento_estado='asignado' if e else 'listo',repartidor_nombre=e['nombre'] if e else None)
        pedidos.update_one({'_id':p['_id']},{'$set':cambios,'$push':{'historial_operaciones':{'accion':'reasignar','responsable':session.get('usuario','administrador'),'fecha':ahora,'motivo':motivo,'anterior':anterior,'nuevo':eid}}},session=tx)
    try:
        with cliente.start_session() as tx: tx.with_transaction(operar)
        flash('Responsable actualizado.','success')
    except ValueError as exc: flash(str(exc),'warning')
    except PyMongoError: flash('No se confirmó la reasignación. Verifica el pedido.','danger')
    return redirect(destino)

@app.get("/business/centro")
@administrador_requerido
def centro_admin():
    periodo, inicio, fin = periodo_business()
    ventas = resumen_ventas(inicio, fin)
    pendientes = {"estado":{"$in":["Pendiente","Aceptado"]}}
    return render_template("centro_admin.html", periodo=periodo, periodos=PERIODOS_BUSINESS, ventas=ventas[0] if ventas else {"total":0,"cantidad":0}, recibidos=pedidos.count_documents({"fecha_registro":{"$gte":inicio,"$lt":fin}}), pickup=pedidos.count_documents(dict(pendientes, modalidad={"$ne":"domicilio"})), delivery=pedidos.count_documents(dict(pendientes, modalidad="domicilio")), tarifa=tarifas_envio())

@app.route("/business/jornada", methods=["GET","POST"])
def jornada_empleado():
    e = empleado_actual()
    if session.get("rol") != "empleado" or not e: abort(403)
    if request.method == "POST":
        accion = request.form.get("accion")
        transiciones = {"iniciar":("fuera","trabajando"),"descanso":("trabajando","descanso"),"regresar":("descanso","trabajando"),"finalizar":(None,"fuera")}
        if accion not in transiciones: abort(400)
        anterior, nuevo = transiciones[accion]
        actual = e.get("jornada_estado","fuera")
        if (anterior is not None and actual != anterior) or (accion == "finalizar" and actual not in ("trabajando","descanso")): abort(409)
        filtro = {"_id":e["_id"],"activo":True,"version":e.get("version",0),"jornada_estado":e.get("jornada_estado",None),"operaciones_version":e.get("operaciones_version",None)}
        if nuevo != "trabajando" and pedidos.count_documents({"asignado_id":str(e["_id"]),"estado":"Aceptado"}):
            flash("Finaliza tus pedidos activos antes de salir de turno.","warning")
            return redirect(url_for("jornada_empleado"))
        ahora = datetime.now(timezone.utc)
        resultado = empleados.update_one(filtro,{"$set":{"jornada_estado":nuevo,"jornada_actualizada":ahora},"$push":{"jornada_historial":{"accion":accion,"fecha":ahora}}})
        if not resultado.modified_count: abort(409)
        return redirect(url_for("jornada_empleado"))
    hoy = datetime.now(ZoneInfo("America/Cancun")).date()
    activo = e.get("jornada_estado") == "trabajando"
    limite = hoy if activo else hoy - timedelta(days=1)
    try:
        fecha = datetime.strptime(request.args.get("fecha", limite.isoformat()), "%Y-%m-%d").date()
    except ValueError:
        fecha = limite
    fecha = min(fecha, limite)
    inicio = datetime.combine(fecha, datetime.min.time(), tzinfo=ZoneInfo("America/Cancun"))
    fin = inicio + timedelta(days=1)
    rango = {"$gte": inicio, "$lt": fin}
    eid = str(e["_id"])
    modo = "tienda" if e["puesto"] == "cajero" else "domicilio"
    realizados = list(pedidos.find({"modalidad": modo, "estado": "Entregado", "pago.empleado_id": eid, "pago.fecha": rango}, {"folio":1,"pago":1}).sort("pago.fecha",-1))
    cancelados = list(pedidos.find({"modalidad":modo,"estado":{"$in":["Cancelado","Rechazado"]},"historial_operaciones":{"$elemMatch":{"empleado_id":eid,"accion":{"$in":["cancelar","rechazar"]},"fecha":rango}}}, {"folio":1,"estado":1,"mensaje_admin":1}))
    total = sum(p.get("pago",{}).get("total_centavos",0) for p in realizados)
    return render_template("jornada.html", empleado=e, horas=horas_jornada(e.get("jornada_historial",[]),inicio.astimezone(timezone.utc),fin.astimezone(timezone.utc)), fecha=fecha.isoformat(), limite=limite.isoformat(), realizados=realizados, cancelados=cancelados, total=total, activo=activo, efectivo=sum(p["pago"]["total_centavos"] for p in realizados if p["pago"].get("metodo")=="efectivo"), tarjeta=sum(p["pago"]["total_centavos"] for p in realizados if p["pago"].get("metodo")=="tarjeta"))

# Panel de administración
@app.route("/admin")
@app.route("/business/admin")
@administrador_requerido
def administracion():
    liberar_reservas_vencidas(cliente, productos, reservas)
    lista = list(productos.find().sort("nombre", 1))
    return render_template(
        "index.html",
        productos=lista,
        categorias=CATEGORIAS,
        estados=ESTADOS
    )


@app.route('/admin/inventario')
@administrador_requerido
def inventario_admin():
    liberar_reservas_vencidas(cliente, productos, reservas)
    return render_template('inventario_admin.html', productos=list(productos.find().sort('nombre', 1)))


# Panel administrativo de pedidos
@app.route("/admin/pedidos")
@administrador_requerido
def administrar_pedidos():

    modalidad = request.args.get("modalidad", "")
    if modalidad not in ("tienda", "domicilio"):
        modalidad = ""
    filtro = {"modalidad": modalidad} if modalidad else {}
    lista = list(pedidos.find(filtro).sort("fecha_registro", -1))
    def estado_visual(p):
        if p.get("estado") == "Entregado" and p.get("pago"):
            return "Realizados"
        return {"Pendiente":"Pendientes", "Aceptado":"Aceptados", "Rechazado":"Rechazados", "Cancelado":"Rechazados"}.get(p.get("estado"), "Otros")
    conteos = {k: sum(estado_visual(p)==k for p in lista) for k in ("Pendientes","Aceptados","Rechazados","Realizados","Otros")}
    estado = request.args.get("estado", "Todos")
    if estado not in conteos: estado = "Todos"
    visibles = [p for p in lista if estado == "Todos" or estado_visual(p)==estado]
    return render_template("admin_pedidos.html", lista_pedidos=visibles, modalidad=modalidad, conteos=conteos, total=len(lista), estado=estado, responsables=list(empleados.find({"activo":True,"jornada_estado":"trabajando"},{"nombre":1,"puesto":1})))


# Actualizar el estado de un pedido
@app.route("/admin/pedidos/<id>/estado", methods=["POST"])
@administrador_requerido
def actualizar_estado_pedido(id):
    destino = url_for("administrar_pedidos", modalidad=request.form.get("modalidad", ""), estado=request.form.get("estado", "Todos"))
    try:
        identificador = ObjectId(id)
    except (InvalidId, TypeError):
        abort(404)
    accion = request.form.get("accion", "")
    mensaje = request.form.get("mensaje", "").strip()
    if accion not in ("aceptar", "preparar", "listo", "rechazar", "cancelar") or len(mensaje)>500 or (accion in ("rechazar", "cancelar") and not mensaje):
        flash("Acción inválida o falta el motivo (máximo 500 caracteres).", "warning")
        return redirect(destino)
    ahora = datetime.now(timezone.utc)
    responsable = session.get("usuario") or "administrador"
    def operacion(tx):
        pedido = pedidos.find_one({"_id": identificador}, session=tx)
        if not pedido or pedido.get("pago") or pedido.get("pase_estado") == "UTILIZADO":
            raise ValueError("Pedido inexistente o ya pagado.")
        estado = pedido.get("estado")
        paso = pedido.get("seguimiento_estado") or ("aceptado" if estado == "Aceptado" else "recibido")
        if estado == "Aceptado" and paso == "recibido": paso = "aceptado"
        cambios = {"fecha_actualizacion": ahora}
        if accion == "aceptar" and estado == "Pendiente":
            cambios.update(estado="Aceptado", seguimiento_estado="aceptado")
        elif accion == "preparar" and estado == "Aceptado" and paso == "aceptado":
            cambios.update(seguimiento_estado="preparando")
        elif accion == "listo" and estado == "Aceptado" and paso == "preparando":
            cambios.update(seguimiento_estado="listo")
        elif ((accion == "rechazar" and estado == "Pendiente") or (accion == "cancelar" and estado == "Aceptado" and paso in ("aceptado", "preparando", "listo"))) and not pedido.get("inventario_restaurado"):
            for item in pedido.get("productos", []):
                cantidad = item.get("cantidad")
                if type(cantidad) is not int or cantidad <= 0 or not ObjectId.is_valid(item.get("producto_id")):
                    raise ValueError("Detalle de inventario inválido; requiere revisión.")
                r = productos.update_one({"_id": ObjectId(item["producto_id"])}, {"$inc": {"existencias": cantidad}}, session=tx)
                if r.matched_count != 1:
                    raise ValueError("Un producto fue eliminado. No se canceló el pedido; revisa el inventario.")
            cambios.update(estado="Rechazado" if accion == "rechazar" else "Cancelado", seguimiento_estado="cancelado", pase_estado="CANCELADO", inventario_restaurado=True, fecha_restauracion=ahora)
        else:
            raise ValueError("La transición solicitada no está permitida.")
        if mensaje: cambios["mensaje_admin"] = mensaje
        pedidos.update_one({"_id": identificador}, {"$set": cambios, "$push": {"historial_operaciones": {"accion": accion, "responsable": responsable, "fecha": ahora, "motivo": mensaje, "estado_anterior": estado, "paso_anterior": paso}}}, session=tx)
    try:
        with cliente.start_session() as tx:
            tx.with_transaction(operacion)
        flash("Pedido actualizado correctamente.", "success")
    except ValueError as error:
        flash(str(error), "warning")
    except PyMongoError:
        app.logger.exception("Error al actualizar pedido")
        flash("No se pudo confirmar la operación. Actualiza y verifica el estado antes de reintentar.", "danger")
    return redirect(destino)


@app.route('/business/productos/nuevo')
@administrador_requerido
def nuevo_producto():
    return render_template('nuevo_producto.html', categorias=CATEGORIAS, estados=ESTADOS)


@app.route("/agregar", methods=["POST"])
@administrador_requerido
def agregar():
    datos = leer_formulario()

    # Todo producto nuevo comienza sin reservas
    datos["reservadas"] = 0

    # Obtener la fotografía seleccionada
    archivo = request.files.get("imagen")

    try:
        nombre_imagen = guardar_imagen(archivo)
    except ValueError as error:
        abort(400, description=str(error))

    # Guardar el nombre de la imagen en MongoDB
    datos["imagen"] = nombre_imagen

    try:
        productos.insert_one(datos)
    except Exception:
        # Evitar dejar una fotografía huérfana si falla MongoDB
        ruta = os.path.join(
            app.config["UPLOAD_FOLDER"],
            nombre_imagen
        )

        if os.path.isfile(ruta):
            os.remove(ruta)

        raise

    return redirect(url_for("administracion"))






# Editar producto
@app.route("/editar/<id>", methods=["GET", "POST"])
@administrador_requerido
def editar(id):
    producto = buscar_producto(id)

    if request.method == "POST":
        datos = leer_formulario()

        # Revisar si seleccionamos una nueva fotografía
        archivo = request.files.get("imagen")
        nombre_nuevo = None

        if archivo and archivo.filename:
            try:
                nombre_nuevo = guardar_imagen(archivo)
                datos["imagen"] = nombre_nuevo
            except ValueError as error:
                abort(400, description=str(error))

        try:
            # Actualizar solo si las nuevas existencias
            # cubren todas las unidades reservadas.
            resultado = productos.update_one(
                {
                    "_id": producto["_id"],
                    "reservadas": {
                        "$lte": datos["existencias"]
                    }
                },
                {
                    "$set": datos
                }
            )

            if resultado.matched_count == 0:
                abort(
                    409,
                    description=(
                        "No puedes reducir las existencias "
                        "por debajo de las unidades reservadas."
                    )
                )

        except Exception:
            # Si falla la actualización, borrar imagen nueva
            if nombre_nuevo:
                ruta = os.path.join(
                    app.config["UPLOAD_FOLDER"],
                    nombre_nuevo
                )

                if os.path.isfile(ruta):
                    os.remove(ruta)

            raise

        # Eliminar fotografía anterior si fue reemplazada
        if nombre_nuevo:
            nombre_anterior = producto.get("imagen")

            if nombre_anterior and nombre_anterior != nombre_nuevo:
                ruta_anterior = os.path.join(
                    app.config["UPLOAD_FOLDER"],
                    nombre_anterior
                )

                if os.path.isfile(ruta_anterior):
                    os.remove(ruta_anterior)

        return redirect(url_for("administracion"))

    return render_template(
        "editar.html",
        producto=producto,
        categorias=CATEGORIAS,
        estados=ESTADOS
    )





# Eliminar producto
@app.route("/eliminar/<id>", methods=["POST"])
@administrador_requerido
def eliminar(id):
    eliminar_producto_seguro(id)
    flash("Producto eliminado correctamente.", "success")
    return redirect(url_for("administracion"))


def eliminar_producto_seguro(id):
    producto = buscar_producto(id)
    def operar(tx):
        # La escritura sobre el producto serializa esta operación con reservas y compras.
        resultado = productos.delete_one({"_id": producto["_id"], "reservadas": 0}, session=tx)
        if resultado.deleted_count != 1:
            raise ValueError("No puedes eliminar un producto con unidades reservadas.")
        if pedidos.find_one({"estado": {"$in": ["Pendiente", "Aceptado"]}, "productos.producto_id": {"$in": [id, producto["_id"]]}}, session=tx):
            raise ValueError("El producto pertenece a un pedido activo. Finaliza o cancela el pedido primero.")
    try:
        with cliente.start_session() as tx:
            tx.with_transaction(operar)
    except ValueError as error:
        abort(409, description=str(error))



# API JSON - Consultar productos
@app.route("/api/productos", methods=["GET"])
def api_listar():
    lista = productos.find().sort("nombre", 1)
    return jsonify([convertir_json(p) for p in lista])


# API JSON - Consultar uno
@app.route("/api/productos/<id>", methods=["GET"])
def api_consultar(id):
    producto = buscar_producto(id)
    return jsonify(convertir_json(producto))


# API JSON - Crear producto
@app.route("/api/productos", methods=["POST"])
@administrador_requerido
def api_crear():
    datos = request.get_json(silent=True)

    if not isinstance(datos, dict):
        return jsonify({"error": "Envía un objeto JSON válido."}), 400

    try:
        datos = validar_producto(datos)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    datos["reservadas"] = 0
    resultado = productos.insert_one(datos)
    datos["_id"] = resultado.inserted_id

    return jsonify(convertir_json(datos)), 201


# API JSON - Actualizar producto
@app.route("/api/productos/<id>", methods=["PUT"])
@administrador_requerido
def api_actualizar(id):
    producto = buscar_producto(id)
    datos = request.get_json(silent=True)

    if not isinstance(datos, dict):
        return jsonify({"error": "Envía un objeto JSON válido."}), 400

    try:
        datos = validar_producto(datos)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    resultado = productos.update_one(
        {"_id": producto["_id"], "reservadas": {"$lte": datos["existencias"]}},
        {"$set": datos}
    )
    if not resultado.matched_count:
        abort(409, description="Las existencias no pueden ser menores que las unidades reservadas.")

    datos["_id"] = producto["_id"]
    return jsonify(convertir_json(datos))


# API JSON - Eliminar producto
@app.route("/api/productos/<id>", methods=["DELETE"])
@administrador_requerido
def api_eliminar(id):
    eliminar_producto_seguro(id)

    return jsonify({"mensaje": "Producto eliminado correctamente."})


# Página de ayuda
@app.route("/ayuda")
def ayuda():
    fecha = datetime.now().strftime("%d/%m/%Y")
    return render_template("ayuda.html", fecha=fecha)


# Errores de MongoDB
@app.errorhandler(PyMongoError)
def error_mongo(error):
    mensaje = "No fue posible conectar con MongoDB."
    if request.path.startswith("/api/"):
        return jsonify({"error": mensaje}), 503
    return render_template("error.html", mensaje=mensaje), 503



# Errores de peticiones
@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(413)
@app.errorhandler(405)
def error_peticion(error):
    mensajes = {400: "La solicitud contiene datos inválidos. Revisa los campos.", 403: "No tienes permiso para esta operación.", 404: "No encontramos el recurso solicitado.", 409: "El estado cambió. Actualiza la página e inténtalo nuevamente.", 413: "El archivo o formulario supera el límite de 5 MB.", 405: "Esta operación no admite el método solicitado."}
    from werkzeug.exceptions import default_exceptions
    mensaje = mensajes.get(error.code, error.description) if error.description == default_exceptions[error.code].description else error.description
    if request.path.startswith("/api/"):
        return jsonify({
            "error": mensaje
        }), error.code

    return render_template(
        "error.html",
        mensaje=mensaje
    ), error.code



if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
