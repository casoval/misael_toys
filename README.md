# Misael Toys

Catálogo público de juguetes sensoriales impresos en 3D.
Proyecto **totalmente independiente** del sistema del centro de terapias
(otra base de datos, otro repo, pensado para vivir en `tienda.neuromisael.com`).

## Versión actual (v1)

- Catálogo público: la página principal **ya muestra los productos directamente**,
  sin pasar por otra página intermedia.
- Filtros dinámicos: categoría, precio, y **cualquier atributo que el administrador
  cree desde el panel** (Material, Edad recomendada, Color, etc.) — no están
  fijados en el código, el admin los controla todo.
- Sin carrito ni pagos todavía: cada producto tiene un botón de **"Consultar por
  WhatsApp"** que arma el mensaje automáticamente. La venta se coordina manual.
- **Precio sugerido calculado automáticamente**: cargas una sola vez el costo de
  tu impresora, tu tarifa de luz y tu mantenimiento anual, y el sistema calcula
  solo el "costo por hora de impresora". Luego, en cada producto, si indicas el
  filamento usado, el peso y las horas de impresión, ves un precio sugerido de
  referencia (considerando fallas de impresión y tu margen de ganancia). El
  precio real que ve el cliente lo sigues escribiendo tú a mano — el sugerido
  es solo una guía.
- Los filtros se aplican sin recargar la página completa (usando HTMX).
- Filtros "inteligentes": solo se muestran categorías/valores que tienen al
  menos un producto disponible (no aparecen filtros que llevarían a "0 resultados").
- Paginación (12 productos por página) para cuando el catálogo crezca.
- Vista previa al compartir un producto por WhatsApp (imagen, nombre y precio
  se ven en la tarjeta de enlace gracias a las meta-etiquetas Open Graph).
- Página 404 propia y `robots.txt` básico ya configurados.
- Filtros colapsables en celular (para no tener que hacer scroll por todos
  los filtros antes de ver un producto).
- Botón de **"Me gusta"** en la ficha de cada producto: cualquier visitante
  puede darle "me gusta" sin necesidad de cuenta (se identifica de forma
  anónima con una cookie, para no contar el mismo voto dos veces desde el
  mismo navegador). En el admin, la lista de productos se ordena por defecto
  de más a menos "me gusta" — así ves de un vistazo qué le gusta más a la
  gente.

- **Envíos a nivel nacional**: aviso visible en la portada, en la ficha de cada
  producto y en el pie de página. El texto se edita en *Configuración del sitio →
  Envíos* (puedes apagarlo o agregar una línea de detalle).
- **Medidas por producto**: largo, ancho y alto en cm, una nota libre (para sets,
  ej. "Anillos de 4 a 8 cm") y una comparación cotidiana (ej. "Cabe en la palma de
  una mano adulta"). Se cargan en *Productos → Medidas*, se muestran en la ficha
  y un resumen corto aparece en la tarjeta del catálogo.

## Panel interno: inventario, ventas y cotizaciones (`/panel/`)

Módulo **privado** (requiere login, `noindex`, fuera del sitemap). El catálogo
público no lo conoce: el cliente nunca ve el stock. Vive en la app `inventario`.

- **Stock por lugar**: cada producto tiene su cantidad en cada ubicación
  (crea tus lugares en *Admin → Ubicaciones*). Todos los usuarios ven cuántos
  hay y dónde. El admin puede **agregar** stock (la primera vez en un lugar queda
  como «cantidad inicial»), **trasladar** entre lugares y **corregir** tras un
  conteo. Todo queda en un historial (quién, cuándo, por qué).
- **Ventas**: el vendedor toca la foto del producto (otra vez para sumar, botón «−»
  para quitar), elige de qué lugar sale y el precio (se llena con el de lista pero
  es editable). **Nunca se bloquea una venta por falta de stock**: si el producto
  existe pero no estaba registrado, o se fabrica para entregar después, la venta
  se hace igual y el stock de ese lugar queda en **negativo** (= unidades por
  cubrir, en rojo). Al agregar stock nuevo se compensa solo; si el producto ya
  estaba físicamente, se corrige con «Corregir cantidad». También se puede vender
  sin descontar de ningún lugar. Se guarda quién vendió y a qué precio. Solo el
  admin puede **anular** una venta (el stock vuelve solo).
- **Descuentos / promociones** (*Admin → Reglas de descuento*): ya vienen las dos
  reglas actuales (5+ productos → 5 %, 10+ → 10 %). Puedes crear más: por
  categoría, por producto, con fechas de vigencia, acumulables o no. Las reglas
  no acumulables no se suman: se aplica solo la que más descuenta.
  **El descuento se calcula producto por producto**: cada línea (cantidad × precio) recibe su propio %
  ya redondeado a entero (0,5 sube) y el total es la suma de las líneas, así nunca hay decimales sueltos.
  El descuento adicional en Bs. se reparte entre las líneas en proporción a lo que valen (suma exacta).
  Cada producto de una venta guarda su descuento (`VentaItem.descuento`), por eso el «monto por ubicación»
  de Ventas suma exactamente el total vendido. Ej.: 10 % sobre 21, 36 y 15 Bs → 2, 4 y 2 = 8 de descuento. Además cada
  venta/cotización admite un descuento adicional manual en Bs.
- **Diseño compacto**: el panel usa todo el ancho de la pantalla. En Vender/Cotizar, en pantallas
  grandes los productos van a la izquierda y el detalle con el total a la derecha (siempre
  visible); en celular, el total queda fijo abajo en una barra delgada y las opciones
  (descuento, cliente, notas) empiezan cerradas para hacer menos scroll.
- **Código de producto** (J001, J002…): cada producto tiene un código único. Es opcional: si lo dejas
  vacío se genera solo (el siguiente libre), y también puedes escribir el que quieras (ej. J025 o
  KIT-01; se guarda en mayúsculas y no se puede repetir). Se edita en *Admin → Productos* (al crear
  uno, el admin ya sugiere el siguiente); los productos existentes se numeran al actualizar
  (`migrate`), en orden de creación.
  - **Se muestra** de forma discreta (pequeño y en gris) donde aparece el nombre: en las tarjetas del
    catálogo (junto al precio), bajo el título de la ficha, en «otros productos», en el panel, en el
    detalle de ventas y cotizaciones, en el recibo y en la cotización en PDF. También viaja en el
    mensaje de WhatsApp de cada producto y como `sku` en los datos estructurados para Google.
  - **Se puede buscar** por código (o por parte de él) en el catálogo público, en Stock, Vender y
    Cotizar, en las listas de Ventas y Cotizaciones (también por nombre, cliente o N°) y en el admin.
- **Orden y búsqueda**:
  - Productos (Stock, Vender y Cotizar): por defecto A-Z por nombre, con selector «Ordenar» para
    cambiar a nombre Z-A, categoría (agrupados, en el orden de las categorías), código, precio, stock o más recientes (se recuerda la última elección).
  - Listas de Ventas y Cotizaciones: más recientes por defecto; también por más antiguos, N°, monto,
    cliente o vendedor/creador. Se busca por código, producto, cliente, vendedor/creador, observaciones
    o N°, y se filtra por rango de fechas (Desde/Hasta) y por usuario (admin).
- **PDFs numerados**: la cotización y el recibo llevan una columna «N°» con el ítem (1, 2, 3…).
- **Tarjetas del panel**: compactas (foto, código, nombre, precio y stock por lugar), hasta 3 por fila
  en celular y muchas más en pantallas grandes. No muestran la descripción.
- **Filtros** (Stock, Vender y Cotizar): los mismos que se van generando en el catálogo público —
  categorías y atributos como Material, Edad o Color (los que tengan «mostrar como filtro»)— más
  precio, «hay en [lugar]» y «solo con stock». Se aplican al instante, sin recargar. Dentro de un
  mismo atributo se suman las opciones; entre atributos distintos se exige cumplir todos.
- **Catálogo imprimible (PDF carta)**: en Stock, Vender y Cotizar, junto a los filtros, hay un selector de
  diseño y el botón «🖨 Catálogo PDF». Abre **en otra pestaña** un PDF en hoja carta con **los productos que estás
  viendo en ese momento** (respeta los filtros, la búsqueda y el orden elegidos). Cada producto lleva foto, nombre,
  precio, descripción corta, código, categoría, medidas y el sello «Recomendado», igual que la tarjeta del
  catálogo público. Nunca muestra stock ni lugares. El encabezado resume los filtros usados y el pie lleva el
  contacto y «Página X de Y». Diseños (se recuerda el último): **4 por hoja** (grande, 2×2), **6** (mediano, 3×2),
  **9** (estándar, 3×3), **12** (compacto, 4×3), **16** (mini, 4×4) y **18** (lista con foto, 2 columnas × 9).
  Junto al botón se ve cuántas hojas saldrán. Los productos ocultos del sitio público («disponible» desactivado) no
  se imprimen, y el tope es de 400 productos por catálogo. El código está en `inventario/catalogo_pdf.py` (los
  diseños se ajustan en `DISENOS`).
- **Recibo de respaldo**: cada venta tiene un botón «Recibo de respaldo (PDF)»
  (una sola hoja, con firmas, marca «ANULADA» si se anuló). No muestra stock ni lugares.
- **Sin decimales**: todo el dinero del panel y de los PDFs se calcula y se muestra
  en enteros (se redondea al entero más cercano; 0,5 sube).
- **Contacto**: en *Admin → Configuración del sitio → Contacto* hay hasta 2 **teléfonos de
  contacto** (los que se muestran en el sitio, las cotizaciones y los recibos) y hasta
  2 **WhatsApp** (se usan solo en los botones que abren WhatsApp, cada uno con un nombre
  opcional como «Ventas»). Pueden ser los mismos números. Con 2 WhatsApp, la burbuja
  del sitio abre un menú para elegir con quién hablar, y cada producto muestra un botón
  por número. Si no hay teléfonos de contacto, se muestran los de WhatsApp.
- **PDFs**: la cotización y el recibo se abren directo en el navegador (no se fuerza la descarga).
- **Página principal**: el panel y su login tienen un enlace «Página principal» para volver al sitio.
- **Acceso**: el sitio público tiene un enlace «Acceder» en el encabezado
  (pantallas grandes) y otro en el pie, que llevan a `/panel/`.
- **Fotos en la cotización**: cada producto lleva una foto pequeña (11 mm, cuadrada y con esquinas
  redondeadas) como referencia para el cliente. Si ningún producto tiene foto, la columna no aparece;
  si solo algunos no tienen, llevan un cuadrito claro. Las fotos se piden ya recortadas a Cloudinary
  (en paralelo y con límite de tiempo); si una falla, esa fila sale sin foto y el PDF se genera igual.
  El recibo de respaldo no lleva fotos.
- **Cotizaciones**: eliges productos y cantidades, ves el total con las
  promociones aplicadas y descargas un **PDF** para el cliente (sin stock ni
  lugares). No descuenta stock.
- **Cotización a medida** (pestaña «A medida», solo admin, `/panel/a-medida/`): para cotizar algo que **no está
  en el catálogo** (un pedido especial, una idea que quizá nunca se venda). No crea un producto, no toca el stock
  ni el sitio público. Cada pieza lleva:
  - **Lo que ve el cliente en el PDF**: nombre, descripción, medidas (opcional) y **hasta 6 fotos** (la primera,
    más grande; las demás en una fila debajo). Las fotos se reducen en el navegador antes de subir y otra vez en
    el servidor (JPEG, máx. 1600 px, se corrige la orientación del celular).
  - **Costo (solo para ti, nunca sale en el PDF)**: filamento (de tu lista de *Filamentos* o «Otro» escribiendo
    su costo por kg), peso en gramos y tiempo de impresión (horas y minutos) **de una sola unidad**. Usa la misma
    fórmula que los productos del catálogo (costo por hora de impresora + fallas + margen, de *Configuración del
    sitio*) y muestra el desglose, el costo estimado y un **precio sugerido**. Tú escribes el **precio final**; si
    lo dejas vacío se rellena con el sugerido, y se avisa si queda por debajo del costo. El costeo es opcional,
    pero «todo o nada»: si escribes una parte, hay que completar las tres.
  - Se pueden agregar varias piezas en una misma cotización. Las promociones por cantidad del catálogo **no** se
    aplican (el precio de cada pieza ya es el final); sí el descuento adicional en Bs.
  - La cotización usa la misma numeración, lista (con insignia «A medida»), búsqueda (por nombre o descripción de
    la pieza) y PDF que las demás. El costeo guardado conserva el costo por kg de ese momento. En el detalle, solo
    el admin ve el costeo y la ganancia. Modelos: `CotizacionItemPersonalizado` y `FotoItemPersonalizado`
    (hacen falta `python manage.py migrate`). Las fotos van a Cloudinary si está configurado, o a `media/`.
- **Ubicaciones por vendedor**: al crear un vendedor se eligen **una o varias ubicaciones** donde
  vende (obligatorio si existen ubicaciones activas); el admin puede cambiarlas después en
  `/panel/usuarios/`. El vendedor ve **su stock** (número grande de la tarjeta, ficha del producto y
  «Solo con stock») y, **en gris y solo como referencia**, el stock de las demás ubicaciones, para saber
  si el producto existe en otro lado. En Vender solo puede descontar de **sus** ubicaciones (también se
  valida en el servidor). El admin y los usuarios sin ubicaciones asignadas (anteriores a este cambio)
  ven todas como propias. Modelo: `PerfilVendedor` (también editable en *Admin → Ubicaciones de los
  vendedores*).
- **Cargar stock en lote** (solo admin, botón «＋ Cargar stock en lote» en Stock, `/panel/carga/`): una tabla
  de productos × ubicaciones donde se escriben las cantidades de muchos productos y se guarda **una sola
  vez** (todo o nada, con historial por cada movimiento). Modo **Sumar** (llegó mercadería: se suma, y compensa
  stock negativo) o **Fijar** (conteo físico: queda esa cantidad). Incluye buscador, filtro por categoría,
  «solo sin stock», «solo los que estoy cambiando», relleno de una columna completa con un valor, `Enter` para
  bajar a la celda de abajo y contador de cambios.
  - **Entradas / lotes y verificación** (solo admin, pestaña «Lotes», `/panel/lotes/`): cada «Guardar todo» (y cada ingreso suelto desde la ficha del producto) crea una **entrada** (lote)
    (N°, fecha, quién, modo, nota). Al guardar se abre el detalle del lote con una tabla *Había → Cambio → Quedó*
    por producto y ubicación. Antes de guardar, cada celda muestra «→ quedará X», se pide confirmación («vas a
    SUMAR / FIJAR…») y el botón se bloquea para evitar doble envío. Los productos con **nombre repetido** (el nombre
    no es único en el catálogo) se marcan «NOMBRE REPETIDO» y hay un filtro para encontrarlos: lo que cargas en uno
    **no** se suma al otro. En `/panel/movimientos/` está el historial de TODOS los movimientos (ingresos, ventas,
    traslados, ajustes) con filtros; el historial de cada producto también muestra «antes → después» y el lote.
    **Cada entrada se imprime en PDF** (botón «🖨 Imprimir PDF», `/panel/lotes/<n>/pdf/`): N°, fecha, quién, tipo, tabla
    Había → Cambio → Quedó, totales por ubicación y firmas; varias hojas si es larga. Es un documento interno (sí muestra
    ubicaciones y cantidades). **Sumas en pantalla**: los chips por ubicación, el resumen «X unidades» y el pie de la tabla
    usan ahora el mismo criterio (neto = igual que la base); lo vendido sin stock se ve aparte como «⚠ N por cubrir (hay M)».
    Modelo: `LoteStock` (+ `MovimientoStock.lote/antes/despues`; hace falta `python manage.py migrate`).
    **Ingresos antiguos**: la migración `0008` agrupa los ingresos y cantidades iniciales anteriores a los lotes en
    entradas, una por **día (hora de Bolivia) + ubicación** (nota «Recreado de ingresos antiguos»). No calcula
    «Había/Quedó» de lo antiguo (la pantalla y el PDF de esas entradas muestran solo «Cantidad»). No cambia ninguna
    cantidad y es reversible. Para ver antes qué haría: `migrate inventario 0007` y luego
    `python manage.py recrear_lotes_antiguos --simular`.
  - **Todo cambio manual de stock es una entrada (lote)**: desde la ficha de un producto, **«Agregar stock»**, **«Trasladar»** y
    **«Corregir cantidad»** dejan cada uno su propia entrada, con número, «Había → Cambio → Quedó», PDF y verificación, igual que
    la carga en lote. Los tipos (filtro en *Entradas*): **Sumar** (mercadería que entra), **Traslado** (de un lugar a otro) y
    **Fijar** (conteo o corrección de cantidad). Quién la verifica: en un ingreso o una corrección, el trabajador de ese lugar; en un **traslado, los dos lugares**: el que **envía** confirma lo que salió y el que **recibe** confirma lo que llegó (cada uno con su observación), y el traslado queda «verificado» solo cuando ambos confirmaron. Un conteo hecho con «Cargar stock en lote → Fijar» sigue sin pedir verificación. El menú avisa cuántas entradas esperan verificación.
  - **Trasladar varios productos a la vez** (Stock → «⇄ Trasladar varios», `/panel/trasladar/`, solo admin): se elige el lugar de
    origen (la lista muestra solo los productos que ahí tienen stock, con búsqueda, filtro por categoría y botón «todo»), el destino
    y las cantidades; la pantalla muestra cómo quedará el stock en los dos lugares. Se guarda **una sola entrada de tipo traslado**
    con todos los productos (un solo número y un solo PDF), **todo o nada**: si falta stock de alguno no se mueve nada y el mensaje
    lista todos los que faltan. Se puede anular completo, como cualquier entrada. El traslado de un solo producto desde su ficha
    sigue disponible (es el mismo servicio, `servicios.trasladar_varios`, con un solo ítem).
  - **Anular una entrada hecha por error** (solo admin, botón «Anular y devolver el stock» al final del detalle de la entrada, como
    con las ventas): se deshacen todos sus movimientos, la entrada queda marcada **ANULADA** (con quién, cuándo y el motivo) y no se
    borra nada. La reversa queda en *Movimientos* como «Entrada anulada» («Anula la entrada #N»), y la entrada original conserva
    intacto lo que había movido. Una entrada anulada ya no pide verificación y su PDF lleva la marca «ANULADA». Igual que con las
    ventas, **nunca se bloquea por falta de stock**: si lo que entró ya se vendió o se movió, el stock queda en negativo (= por cubrir)
    y la pantalla lo **avisa antes de confirmar**. Si la entrada era el ajuste de una verificación de stock, esa verificación vuelve a
    «por revisar». Una anulación no se puede deshacer: si fue un error, se registra la entrada de nuevo. Modelo: `LoteStock.anulado…` y
    `MovimientoStock.anula_lote` (hace falta `python manage.py migrate`; la migración `0010` solo agrega columnas con valores por defecto).
  - **Verificación de entradas** (pestaña «Entradas»): cada entrada nueva queda «por verificar». El **trabajador del lugar**
    (usuario con esa ubicación asignada en *Ubicaciones del vendedor*) la abre, revisa que coincida y toca «Confirmar»,
    con una **observación** opcional («faltaron 2 cubos»). Se verifica **por ubicación** (si la entrada tocó Casa y Local, cada
    trabajador confirma lo suyo). Se ve el estado (Por verificar / Parcial / Verificada / Verificada con observación) en la lista,
    el detalle y el PDF, con quién y cuándo. Filtro «Por verificar»; el menú muestra cuántas hay pendientes. El admin puede
    reabrir una verificación hecha por error. Los conteos (modo fijar), los ajustes y las entradas anteriores a esta función no
    piden verificación.
  - **Verificación de stock** (pestaña «Verificar»): el encargado elige su ubicación, escribe lo que **cuenta físicamente** y el
    sistema lo compara con lo registrado (diferencia en vivo, «conteo a ciegas», «rellenar con lo del sistema»). Puede hacerse
    cuando se quiera; si pasan **7 días** sin una verificación *completa* de una ubicación, se avisa en Stock y en el menú
    (`STOCK_VERIFICACION_DIAS` en settings para cambiar los días). **Registrar la verificación NO cambia el stock**: deja las
    diferencias a la vista y un **administrador** decide en cada una si «Ajustar el stock a lo contado» (suma la diferencia al
    stock de hoy, sin pisar ventas posteriores, y queda en el historial) o «Dejar el stock como está». Historial con filtros en
    `/panel/verificaciones/`. Importante: asigna a cada trabajador sus ubicaciones; un usuario sin ubicaciones asignadas se
    trata como dueño de todas.
  - **Observación por producto al verificar el stock**: junto a cada producto hay un espacio «Observación» (opcional, hasta 300
    caracteres) para anotar información del conteo («2 rotos», «caja dañada», «estaba en otro estante»). Se guarda con la verificación y
    se ve en su detalle (con un contador «Con observación») y en su PDF (la columna aparece solo si hay alguna observación). Una
    observación exige la cantidad contada de ese producto (si no, no se guarda nada y se avisa cuál falta). `Enter` en la observación
    no envía el formulario. Modelo: `VerificacionStockItem.observacion`.
  - **PDFs de la verificación de stock**: (1) **Hoja de conteo** (`/panel/hoja-conteo/?ub=<id>`, botón en *Stock* y en
    *Verificar*): el stock actual de una ubicación, agrupado por categoría, con casillas vacías «Contado» y «Observación» y
    renglones libres para productos que aparezcan y no estén en la lista; es solo una ayuda, **no cambia el stock**. Opciones:
    `&ciego=1` (sin las cantidades del sistema) y `&todos=1` (todo el catálogo, no solo lo que tiene stock). Cada trabajador
    obtiene la de sus ubicaciones. (2) **PDF de cada verificación** (`/panel/verificaciones/<n>/pdf/`, botón en el detalle y en la
    lista): quién contó, dónde y cuándo, cada producto con Sistema / Contado / Diferencia (las diferencias primero), qué decidió
    el administrador y firmas; `?solo=diferencias` lista únicamente lo que no cuadró. Varias hojas si es larga.
  - **Stock por lugar en las tarjetas**: al filtrar por un lugar (botón de resumen o «Hay en…»), el círculo de cada producto
    muestra el stock **de ese lugar**, aparece la etiqueta **«Total N»** con el de todos los lugares, y ese lugar se resalta en la
    lista de abajo. El resumen de arriba dice, por ejemplo, «62 unidades en Suc. Camacho (107 en total)». Sin filtro de lugar, el
    círculo es el total de siempre.
  - **Stock reordenado y más claro**: arriba, «Stock por lugar» con una tarjeta por lugar (unidades, productos con stock y sin
    stock) y una de **«Todos los lugares»** (el total general). Esos totales son del lugar completo y **no cambian con los
    filtros**; tocar una tarjeta filtra por ese lugar y tocar «Todos los lugares» quita el filtro. Debajo, el resumen de lo que
    estás viendo, en dos líneas («Mostrando 3 de 5 productos · solo los que hay en Suc. Camacho» / «Esos productos suman 3
    unidades en Suc. Camacho y 7 unidades en todos los lugares»). La tabla tiene columnas «Mi stock / Otros lugares / Total».
    La ficha del producto muestra también el total en todos los lugares.
  - **Pestañas de Stock** (`Stock · Más vendidos · Sin reponer`):
    - **Más vendidos** (`/panel/mas-vendidos/`): ranking con imagen del producto más vendido al menos vendido (unidades,
      Bs. cobrados con descuentos, n.º de ventas, última venta y **stock actual**, avisando si lo más vendido está agotado).
      Filtros: período (7/30/90 días, año, todo, o fechas), categoría, lugar de donde salió, búsqueda; opción de mostrar los que
      no se vendieron. El administrador ve todas las ventas; un vendedor, solo las suyas (igual que en Ventas). No cuenta
      ventas anuladas.
    - **Sin reponer** (`/panel/sin-reponer/`): productos **sin stock que todavía no se reponen**, con desde cuándo están
      agotados (la última salida), la última reposición, cuánto se vendía (últimos 90 días) y **dónde sí hay** (para trasladar).
      Orden: más tiempo agotados (por defecto), más tiempo sin reposición, los que más se vendían, nombre. Por lugar (o «mis
      lugares»). Los que nunca tuvieron stock van aparte, al final.
  - **Miniatura de la foto junto al nombre del producto** (para reconocerlo de un vistazo, ocupa poco espacio): en el detalle de
    ventas y de cotizaciones, entradas, movimientos y detalle de verificaciones (pantallas); y en el PDF del **recibo de venta**
    (sigue cabiendo siempre en una hoja), el de **entradas**, la **hoja de conteo** y el de **verificaciones**. Si ningún producto del
    documento tiene foto, la columna no aparece; si algunos no tienen, llevan un cuadrito claro. Las fotos se bajan en paralelo con un
    **tiempo máximo total de 25 s**: si la nube está lenta, las que falten salen sin foto en vez de colgar el PDF.
  - **Pendientes al final de Stock**: los avisos «Toca verificar el stock de…», «entradas por verificar» y «verificaciones con
    diferencias» van en un bloque «Pendientes» al final de la pantalla de Stock (los contadores rojos del menú avisan desde arriba).
- **Más información en Stock / Vender / Cotizar**: resumen por ubicación (unidades, productos con stock, por
  cubrir; se toca para filtrar), filtro de **estado del stock** (con stock, stock bajo (queda 1 unidad), agotado, sin stock aquí
  pero hay en otra ubicación, agotado en todas, por cubrir), y en Stock una **vista «Tabla»** con una columna
  por ubicación, totales de lo que se está viendo y orden al tocar el título de cada columna. En **Ventas**:
  filtro «salió de [ubicación]», resumen por ubicación (monto neto: cada producto trae guardado su
  descuento, así la suma por ubicación cuadra exacto con el total vendido) y los
  5 productos más vendidos.
- **Usuarios** (solo admin, `/panel/usuarios/`): crear vendedor = usuario +
  contraseña (sin restricciones de formato ni de largo) + ubicaciones. Se puede cambiar la
  contraseña y desactivar. Los vendedores no entran a `/admin/`. Como las
  contraseñas no se validan, el login se bloquea 10 min tras 8 intentos fallidos.

Después de actualizar: `pip install -r requirements.txt` y `python manage.py migrate`.
Quién es «administrador» del panel: cualquier usuario con `is_staff` (tu superusuario).
Tests: `python manage.py test`.

## Cómo correrlo en local

```bash
python3 -m venv venv
source venv/bin/activate          # en Windows: venv\Scripts\activate
pip install -r requirements.txt

python manage.py migrate
python manage.py createsuperuser  # para entrar al panel de administración

# (opcional) crea categorías, filtros y 4 productos de ejemplo para probar:
python manage.py datos_demo

python manage.py runserver
```

Luego abre:
- **http://127.0.0.1:8000/** → catálogo público
- **http://127.0.0.1:8000/admin/** → panel de administración

## Cómo cargar productos reales

Todo se gestiona desde `/admin/`, sin tocar código:

1. **Configuración del sitio** → nombre de la tienda, número de WhatsApp,
   teléfono, texto de bienvenida.
2. **Categorías** → crea las que necesites (ej. "Sensorial táctil").
3. **Atributos (filtros)** → crea el filtro que quieras (ej. "Material") y
   sus valores posibles (ej. "PLA", "PETG") desde la misma pantalla.
4. **Filamentos** → carga los tipos de filamento que usas y su costo por kg
   (ej. "PLA blanco" → Bs. 90/kg). Si el precio del rollo sube, lo actualizas
   aquí una sola vez y afecta el cálculo de todos los productos que lo usan.
   - **Truco para el atributo "Color"**: al crear los valores de color dentro
     de un atributo (ej. Atributo "Color" → valor "Azul"), hay un campo
     `color_hex` opcional. Si lo llenas con un código de color (ej. `#3B82F6`),
     en el catálogo aparece un redondito de ese color en vez del nombre en
     texto. Para un color variado, escribe la palabra `multicolor` (se dibuja
     un redondito estilo arcoíris). Si no sabes el código exacto de un color,
     déjalo vacío y se mostrará el nombre en texto normalmente.
5. **Configuración del sitio** → además de nombre/WhatsApp/teléfono, completa
   la sección "Costo de la impresora": cuánto costó, vida útil estimada,
   consumo eléctrico, tarifa de luz, mantenimiento anual y horas de uso al
   año. Ahí mismo verás el "costo por hora de impresora" ya calculado. También
   defines tu % de fallas esperadas y tu % de margen de ganancia.
6. **Productos** → nombre, precio, descripción, categoría, selecciona los
   valores de atributo que apliquen, y sube las fotos (puedes subir varias,
   la primera es la que aparece en la tarjeta del catálogo). En la sección
   "Cálculo de costos" indica el filamento, el peso en gramos y las horas de
   impresión — al guardar verás el costo estimado y el precio sugerido.

Los filtros del catálogo público se arman **solos** a partir de lo que hayas
cargado — si creas un atributo nuevo, aparece como filtro automáticamente.

## Siguientes pasos (no incluidos en esta versión)

- Carrito de compras y checkout.
- Registro de pedidos con estados (pendiente/pagado/entregado).
- Pagos en línea.
- Despliegue en producción (Postgres, Gunicorn, Nginx, subdominio
  `tienda.neuromisael.com`, almacenamiento externo de imágenes tipo
  Cloudinary/S3 en vez de disco local).

## Estructura del proyecto

```
config/         # settings y urls del proyecto
catalogo/       # única app: modelos, vistas, admin del catálogo
templates/      # HTML (base.html + templates de catalogo/)
static/css/     # estilos propios (sin frameworks pesados)
```