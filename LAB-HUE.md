# Iluminación del AdmiraNeXT Lab · 18 octubre 2026

OraculoMacMini · Gran de Gràcia, primera planta. Misión FLT-102542 · iluminación reactiva del Lab. Encargo #6465 · recuperar Hue y conectar mascotas.

## Orden de Carlos

Primera submisión del día: abrir Bugito → rojo; incidencia abierta → amarillo; abrir Supervisor → verde; cierre de incidencia por Supervisor → blanco original. Objetivo físico: luminaria del techo, identificada y comprobada con la Insta360 existente.

## Resultado comprobado

El concentrador anterior de AdmiraBot se ha vinculado de nuevo tras pulsar Carlos su botón físico. Su identificación, dirección actual, clave, objetivo, capacidades, estado de referencia y mapa de eventos están guardados en `ADMIRANEXT_LAB_HUE_CONFIG` de la bóveda. La entrada compatible con el bot anterior está en `ADMIRABOT_HUE_API`. Ambos valores se escribieron y leyeron de vuelta. No copiar sus valores a Git, Telegram ni URLs públicas.

La luminaria del techo es la luz 9, «Lampara Despacho», modelo 4023331P6, producto Hue Amaze Pendant, de Signify. El concentrador devuelve `type=Color temperature light`; sus capacidades de control son brillo y `ct` (153–454), sin `xy` ni gama de color. Es la única luz que figura alcanzable; las cuatro bombillas, dos barras y lámpara Proyector con RGB constan sin conexión.

Se verificó físicamente la identidad del plafón: brillo 254 → 25 → 254; tres imágenes recientes de la Insta360 muestran el cambio. Se restauraron encendido, brillo 254 y blanco ct 366. Los recortes siguientes muestran solo la luminaria, sin publicar personas ni el resto del Lab:

| Antes | Atenuada | Restaurada |
| --- | --- | --- |
| ![Techo antes](docs/lab-hue-2026-10-18/techo-antes.png) | ![Techo atenuado](docs/lab-hue-2026-10-18/techo-atenuado.png) | ![Techo restaurado](docs/lab-hue-2026-10-18/techo-restaurado.png) |

La captura fallaba porque un go2rtc de arranque y el servicio administrado competían por los puertos y la cámara. Se retiraron el proceso antiguo y su FFmpeg huérfano; se recuperó el único servicio de captura administrado. Para observar el techo se pausó temporalmente el detector, se guardó el encuadre inicial, se inclinó la cámara desde el controlador existente y se restauraron encuadre y detector al acabar. No se movieron ventanas.

## Pendiente real

La luz del techo identificada no puede emitir rojo, amarillo ni verde. No se ha activado automatización ni se ha simulado su resultado. Para completar el contrato de Carlos hace falta un objetivo de techo con capacidad RGB, o que Carlos cambie expresamente el destino. Después: identificar el objetivo por cámara, guardar la selección en bóveda, conectar los eventos auténticos de las mascotas e incidencias y verificar el ciclo completo. Varias incidencias simultáneas no deben devolver blanco mientras siga otra abierta. Una orden aceptada por Hue no equivale a prueba óptica del color.

## English

The Lab ceiling pendant was physically identified with the existing Insta360 by dimming and restoring it. Hue identifies light 9 as a Hue Amaze Pendant, model 4023331P6, supporting brightness and white colour temperature only. The requested red/yellow/green/white automation remains pending a colour-capable ceiling target. Pairing credentials and configuration were stored in the fleet vault and read back. Original brightness, white temperature and camera pose were restored; no colour automation is active.
