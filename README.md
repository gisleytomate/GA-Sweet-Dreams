# 🍰 G&A Sweet Dreams

## Sistema web de gestión de pastelería con reservas temporales y códigos QR

G&A Sweet Dreams es una aplicación web desarrollada con Python, Flask y MongoDB Atlas que permite administrar productos de pastelería, consultar un catálogo, realizar reservas temporales, gestionar un carrito de compras y acceder a las fichas de los productos mediante códigos QR.

La aplicación cuenta con una interfaz en tonos rosa y dorado, diseñada para facilitar la navegación y la administración de productos.

## Objetivo

Desarrollar e implementar una aplicación web que integre operaciones CRUD, una API REST, control de inventario, reservas temporales de productos y generación de códigos QR, utilizando Flask y MongoDB Atlas, con control de versiones en GitHub y despliegue en Render.

## Tecnologías utilizadas

- Python
- Flask
- MongoDB Atlas
- PyMongo
- HTML5
- CSS3
- Bootstrap 5
- JavaScript
- Librería qrcode
- Pillow
- Git y GitHub
- Render
- Gunicorn

## Funcionalidades principales

### 1. Administración de productos (CRUD)

El sistema permite registrar, consultar, editar y eliminar productos de pastelería, así como administrar sus datos y existencias.

### 2. Catálogo de productos

Los clientes pueden consultar los productos disponibles, sus precios y su información.

### 3. Carrito de compras

Permite agregar productos, modificar cantidades, eliminar artículos y consultar el importe de la compra.

### 4. Reservas temporales

El sistema permite reservar productos durante 5 minutos.

Durante ese periodo:

- Se muestra un contador regresivo.
- Las unidades reservadas dejan de estar disponibles para otros clientes.
- Las reservas se almacenan en MongoDB.
- El cliente puede cancelar su reserva.
- Si el tiempo termina, las unidades se liberan.
- Si el cliente confirma la compra, las existencias se descuentan definitivamente.

### 5. Control de inventario

El sistema calcula las unidades disponibles considerando las existencias y las reservas activas.

Esto permite evitar que se ofrezcan unidades que ya están apartadas.

### 6. Códigos QR

Cada producto dispone de una ficha pública y un código QR.

Al escanearlo desde un celular, el usuario puede consultar:

- Nombre del producto.
- Categoría.
- Descripción.
- Precio.
- Unidades disponibles.

El código QR dirige a la aplicación publicada en Render y permite consultar la información actualizada del producto.

### 7. API REST

La aplicación incluye una API JSON para consultar y administrar productos.

### 8. Panel de administración

Permite gestionar los productos del catálogo mediante las funciones administrativas implementadas en el sistema.

## Información de los productos

Los productos incluyen datos como:

| Campo | Descripción |
|---|---|
| nombre | Nombre del producto |
| categoria | Tipo de postre |
| descripcion | Información del producto |
| estado | Estado del producto |
| precio_centavos | Precio almacenado en centavos |
| existencias | Cantidad registrada en inventario |
| reservadas | Unidades apartadas temporalmente |

### Categorías

- Pasteles
- Cupcakes
- Galletas
- Cheesecakes
- Macarons
- Postres especiales

### Estados

- Disponible
- Agotado
- Por encargo

## Base de datos

El proyecto utiliza MongoDB Atlas como base de datos NoSQL.

La aplicación almacena información de los productos y de las reservas necesarias para controlar las existencias.

Para las pruebas se utilizó una base de datos independiente, evitando modificar los productos e inventarios del entorno principal.

La conexión se configura mediante la variable de entorno `MONGO_URI`.

## API REST

Entre los endpoints documentados del sistema se encuentran:

| Método | Endpoint | Función |
|---|---|---|
| GET | `/api/productos` | Consultar productos |
| GET | `/api/productos/<id>` | Consultar un producto |
| POST | `/api/productos` | Registrar un producto |
| PUT | `/api/productos/<id>` | Actualizar un producto |
| DELETE | `/api/productos/<id>` | Eliminar un producto |

### Ejemplo de JSON

```json
{
  "nombre": "Pastel de chocolate",
  "categoria": "Pasteles",
  "estado": "Disponible"
}
```

## Fichas públicas y códigos QR

| Ruta | Función |
|---|---|
| `/ficha/<id>` | Mostrar la ficha pública del producto |
| `/qr/producto/<id>` | Generar el código QR del producto |

El código QR contiene una dirección pública de Render, por lo que puede utilizarse desde otros dispositivos con conexión a internet.

## Instalación local

### 1. Clonar el repositorio

```bash
git clone -b proyecto-final-qr https://github.com/gisleytomate/GA-Sweet-Dreams.git
cd GA-Sweet-Dreams
```

### 2. Crear un entorno virtual

```bash
python -m venv .venv
```

En Windows, activar el entorno:

```powershell
.\.venv\Scripts\Activate.ps1
```

### 3. Instalar las dependencias

```bash
python -m pip install -r requirements.txt
```

### 4. Configurar MongoDB Atlas

Crear la variable de entorno `MONGO_URI` con una cadena de conexión válida.

No publicar contraseñas, claves ni archivos con credenciales privadas en GitHub.

### 5. Ejecutar la aplicación

```bash
python app.py
```

Abrir en el navegador:

`http://127.0.0.1:5000`

## Publicación

**Repositorio GitHub:**

https://github.com/gisleytomate/GA-Sweet-Dreams

**Rama del proyecto final:**

`proyecto-final-qr`

**Aplicación publicada en Render:**

https://ga-sweet-dreams-2.onrender.com

La aplicación utiliza MongoDB Atlas y se encuentra publicada como servicio web en Render.

## Pruebas realizadas

Durante el desarrollo se realizaron pruebas de:

- Operaciones CRUD.
- Consulta del catálogo.
- API JSON.
- Conexión con MongoDB Atlas.
- Carrito de compras.
- Reserva temporal de productos.
- Descuento de unidades disponibles durante una reserva.
- Cancelación de reservas y recuperación de existencias.
- Vencimiento automático después de 5 minutos.
- Confirmación de compra y actualización del inventario.
- Generación de códigos QR.
- Acceso a las fichas mediante un celular.
- Publicación de la aplicación en Render.
- Sincronización del código con GitHub.

También se contemplaron pruebas de acceso a productos inexistentes y de reservas simultáneas entre clientes.

## Control de versiones

El proyecto utiliza Git y GitHub para registrar los cambios realizados durante el desarrollo.

La versión final con códigos QR se encuentra en la rama `proyecto-final-qr`.

## Conclusión

G&A Sweet Dreams integra una aplicación web de pastelería con una base de datos NoSQL, un sistema de administración de productos, carrito de compras, reservas temporales y códigos QR.

El proyecto permite aplicar conocimientos de desarrollo web, bases de datos, validación de existencias, control de versiones y despliegue de aplicaciones en la nube.

La incorporación de reservas temporales y códigos QR amplía las funciones del CRUD original y permite consultar información actualizada de los productos desde diferentes dispositivos.
## Aplicaciones instalables (PWA)
- Clientes: `/tienda`; Business: `/business`. Cada portal tiene manifest, identidad e iconos propios; comparten origen, alcance y service worker para conservar las rutas existentes.
- En Chrome/Edge usar Instalar; en iOS Safari usar Compartir > Añadir a pantalla de inicio. La disponibilidad depende del navegador. HTTPS requerido fuera de localhost.
- Sin conexión solo se muestra una pantalla informativa pública. No se almacenan páginas privadas, QR, datos de clientes, respuestas API ni pagos en Cache Storage. No hay cola de operaciones offline.
- Pruebas: instalar ambos portales, abrir cada icono, comprobar sesiones, desconectar y recargar, reconectar, validar cámara y completar un pedido de prueba.
