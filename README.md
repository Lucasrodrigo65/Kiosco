# Sheken drinks · Sistema de kiosco

Aplicación de escritorio para manejar la caja, el inventario, las promos, los envases con seña, la auditoría y la contabilidad de un kiosco o almacén.

Hecha en Python con Tkinter. No necesita instalar librerías externas.

## Cómo iniciar

**Opción 1 (recomendada):** doble clic en `iniciar.bat` (abre la aplicación sin ventana de consola y evita abrir dos copias al mismo tiempo).

**Opción 2:** desde una terminal:

```bash
python negocio.py
```

Para ejecutar solo el respaldo diario en modo silencioso (usado por el Programador de tareas de Windows):

```bash
pythonw negocio.py --backup-solo
```

Requiere Python 3.10 o superior (Tkinter viene incluido en la instalación normal de Windows).

## Instalar en el cliente (versión .exe)

Para el kiosco conviene distribuir un ejecutable, sin pedirle al cliente que instale Python:

1. En la PC de desarrollo, ejecutá `construir_exe.bat`.
2. Se genera `dist\ShekenDrinks.exe` junto con `dist\actualizacion.json` y `dist\LEEME.txt`.
3. Copiá el contenido de `dist` a una carpeta con permisos de escritura en la PC del cliente, por ejemplo `C:\ShekenDrinks`.
4. El cliente abre `ShekenDrinks.exe` con doble clic.

> **Importante:** no instalar dentro de `C:\Program Files`. La aplicación necesita escribir la base de datos, las copias de seguridad y las actualizaciones en su propia carpeta.

La base `sistema_negocio.db`, la carpeta `backups` y los registros se crean junto al ejecutable.

Si Windows muestra el aviso de SmartScreen por ser un programa nuevo, hay que elegir **Más información → Ejecutar de todas formas**. Para evitarlo haría falta firmar el ejecutable con un certificado de código (opcional y pago).

## Actualizaciones automáticas

La aplicación puede consultar un archivo `version.json` publicado en internet y avisar cuando hay una versión nueva.

- **Al abrir** (si está activado) consulta en segundo plano, sin frenar la caja.
- **Herramientas → Buscar actualizaciones...** consulta manualmente.
- Si aceptás, descarga el `.exe`, verifica su **SHA-256**, crea una copia de seguridad y se reinicia con la versión nueva.
- Si en el aviso elegís **No**, la aplicación vuelve a preguntar más adelante.
- Si ya descargaste la versión y preferís no reiniciar en ese momento, se instala sola al cerrar.
- Si en el aviso automático elegís **Cancelar**, se omite esa versión hasta que salga otra.
- **La base de datos, los productos y las copias de seguridad no se tocan.**
- Si algo falla, queda `ShekenDrinks_anterior.exe` para volver atrás y `actualizacion.log` con el detalle.

### Configurar la dirección

La dirección se guarda en `actualizacion.json`, al lado del ejecutable:

```json
{
  "url_version": "https://github.com/Lucasrodrigo65/Kiosco/releases/latest/download/version.json",
  "verificar_al_iniciar": true,
  "timeout_segundos": 10
}
```

También se puede cambiar desde **Herramientas → Configurar actualizaciones...** (requiere administrador). Esa dirección queda fija en todos los clientes; después cada versión nueva se publica en el mismo lugar.

Al compilar, `construir_exe.bat` copia `actualizacion.json` a `dist` solo si la configuración de la raíz tiene una dirección cargada. Así una recompilación no borra una URL ya configurada.

La forma más simple de dejar todo listo es ejecutar `publicar_version.py`: escribe la misma dirección en la raíz y en `dist\actualizacion.json`.

## Publicar una versión nueva

Requisitos solo para publicar (el cliente no instala nada):

```bash
python -m pip install --upgrade pyinstaller
```

Opcional: [GitHub CLI](https://cli.github.com/) instalado con `gh auth login`. Si no está, `--publicar` usa la API de GitHub con las credenciales que git ya tiene guardadas (basta con haber hecho `git push` alguna vez).

### Forma automática

```bash
python publicar_version.py --version 1.0.1 --repo Lucasrodrigo65/Kiosco --notas "Se agregó la solapa Envases" --build --publicar
```

Ese comando:

1. Actualiza `APP_VERSION` en `negocio.py`.
2. Compila `dist\ShekenDrinks.exe`.
3. Calcula el SHA-256 y genera `dist\version.json`.
4. Genera `dist\actualizacion.json` con la dirección estable de GitHub.
5. Arma `dist\ShekenDrinks_instalacion_1.0.1.zip` (exe + config + `LEEME.txt`) para clientes nuevos.
6. Crea el release `v1.0.1` y sube el `.exe`, el `version.json` y el ZIP. Si el release ya existe, reemplaza los archivos.

Sin `--publicar` solo genera los archivos y muestra los pasos para subirlos a mano.

### Forma manual

1. Cambiá `APP_VERSION` en `negocio.py` (por ejemplo a `1.0.1`).
2. Ejecutá `construir_exe.bat`.
3. Generá los archivos:

   ```bash
   python publicar_version.py --version 1.0.1 --repo Lucasrodrigo65/Kiosco --notas "Novedades"
   ```

4. En GitHub, entrá a **Releases → Draft a new release**.
5. Creá el tag `v1.0.1`.
6. Subí `dist\ShekenDrinks.exe`, `dist\version.json` y `dist\ShekenDrinks_instalacion_1.0.1.zip` como archivos del release.
7. Publicá el release.

El repositorio debe ser **público** para que la app pueda descargar sin usuario ni contraseña. El código de la app queda visible si el repositorio es público; si querés mantenerlo privado, se puede alojar `version.json` y el `.exe` en cualquier servidor HTTPS propio.

### Formato de `version.json`

```json
{
  "version": "1.0.1",
  "archivo": "ShekenDrinks.exe",
  "url": "https://github.com/Lucasrodrigo65/Kiosco/releases/download/v1.0.1/ShekenDrinks.exe",
  "sha256": "hash de 64 caracteres",
  "tamano": 12345678,
  "fecha": "2026-12-06 12:00:00",
  "notas": "Se agregó la solapa Envases"
}
```

La app exige el `sha256` para instalar: si el archivo descargado no coincide, cancela la actualización.

## Qué incluye

### Inicio
- Resumen del día: ventas, unidades, ticket promedio y ganancia estimada (oculta en Modo Cajero).
- Productos con stock bajo.
- Productos más vendidos de los últimos 30 días.
- Últimas ventas. Doble clic para ver el ticket.
- Accesos rápidos a Caja, Productos, Promos y Contabilidad.

### Caja
- Escaneo de código de barras o búsqueda por nombre, categoría o `promo`.
- Si el código no existe, ofrece crear el producto al instante (requiere clave de administrador).
- Carrito con suma, resta, quita y vaciado.
- Control de stock consolidado (productos sueltos + promos) y bloqueo de productos vencidos.
- Cobro en efectivo, tarjeta o transferencia con cálculo automático del vuelto.
- Ticket de venta con opción de copiarlo.
- Atajo **F5** para cobrar.

### Productos *(requiere administrador)*
- Alta y edición de productos.
- Código de barras, nombre, categoría, precio, costo, margen en tiempo real, stock, stock mínimo y fecha opcional de vencimiento (`Vender hasta`).
- Búsqueda por nombre, código o categoría.
- Filtros por categoría, stock bajo, vencimientos y productos desactivados.
- Ordenamiento por columna.
- Desactivar/reactivar productos sin perder el historial de ventas.
- Exportación del inventario a CSV.
- Importación de listas desde Excel (`.xlsx`, `.xlsm`) o CSV.

### Promos *(requiere administrador)*
- Armador de combos con varios productos y precio especial.
- Cálculo automático de stock disponible según los componentes y control de vencimientos.
- Descuento automático de stock de cada ingrediente al cobrar la promo (y restauración si se elimina la venta).

### Envases y señas
- Registro de clientes que se llevan envases con una seña: nombre, teléfono, tipo de envase, cantidad y monto dejado.
- Totales en pantalla: plata en poder, envases entregados y registros pendientes.
- Lista con búsqueda por cliente, teléfono o envase y filtros **Pendientes / Devueltos / Todos**.
- Cuando el cliente vuelve, seleccioná el registro y tocá **Devolver seña** (o doble clic): queda cerrado con fecha y hora.
- Editar o eliminar registros; cada acción queda registrada en auditoría.
- Disponible también en Modo Cajero, porque se usa en el mostrador.
- La seña es plata en poder: no se cuenta como venta ni afecta el stock.

### Contabilidad y Auditoría *(requiere administrador)*
- Filtros por hoy, ayer, semana, mes, año, histórico o rango de fechas.
- Totales, cantidad de ventas, ticket promedio, unidades y ganancia estimada.
- Detalle de cada venta y vista de ticket.
- Eliminar una venta (crea backup previo, devuelve stock y registra en auditoría).
- Exportar ventas a CSV.
- Reiniciar historial con reautenticación y confirmación escrita (`BORRAR`).
- **Registro de auditoría** (**Herramientas → Registro de auditoría...** o botón **Auditoría**): historial de acciones críticas con filtros, exportación a CSV, auto-limpieza configurable (por defecto > 90 días) y depuración manual protegida.

## Seguridad y Modo Cajero
- En el primer acceso administrativo, el sistema pide crear la contraseña de administrador (se guarda cifrada con PBKDF2 en la base de datos, nunca en texto plano en el código).
- Se puede cambiar desde **Archivo → Cambiar contraseña de administrador...**.
- Bloqueo automático por inactividad (por defecto 5 minutos, configurable).
- Las exportaciones CSV, configuraciones, restauración de copias y pestañas de Productos, Promos y Contabilidad están restringidas al administrador.

## Atajos

| Tecla | Acción |
|---|---|
| F1 | Ayuda |
| F2 | Ir a Caja y escanear |
| F3 | Ir a Productos y buscar |
| F4 | Ir a Promos |
| F5 | Cobrar la venta |
| F6 | Ir a Envases y señas |
| Ctrl+S | Guardar producto |
| Supr | Quitar producto del carrito |
| Esc | Cerrar ventanas emergentes |

## Datos y copias de seguridad

- La base de datos es `sistema_negocio.db`, en la misma carpeta del programa.
- Se crea una copia diaria verificada (`PRAGMA integrity_check`) en la carpeta `backups`, con actualización periódica cada hora si hubo movimientos y al cerrar.
- Desde **Archivo → Configurar copias de seguridad y otro disco...** se puede elegir una carpeta de respaldo en **otro disco/unidad**, ajustar la retención separada (copias diarias y por eventos), configurar el auto-bloqueo y programar una tarea diaria automática en Windows.
- Desde **Archivo → Restaurar copia de seguridad...** se puede restaurar cualquier copia verificada (con respaldo previo automático del estado actual).
- Los errores inesperados se registran en `sistema.log`.

## Estructura de la base

- `productos`: código, nombre, precio, stock, costo, categoría, stock mínimo, estado y fecha límite de venta.
- `promos` y `promo_items`: definición de combos y cantidades por ingrediente.
- `ventas` y `detalle_ventas`: cabecera de venta y detalle histórico con precio, costo y descripción al momento de la venta.
- `envases`: cliente, teléfono, tipo y cantidad de envases, seña, fecha de entrega, estado y fecha de devolución.
- `configuracion`: parámetros de seguridad, contraseña cifrada y copias de seguridad.
- `auditoria`: registro de cambios críticos y acciones administrativas.

## Notas

- Los precios y subtotales se muestran en formato argentino: `$ 1.234,56`.
- Los CSV se guardan con separador `;` y codificación UTF-8 para abrirlos directamente en Excel.
- Si se elimina una venta, el stock se restaura automáticamente.
- Si se reinicia el historial, el stock no se modifica.
