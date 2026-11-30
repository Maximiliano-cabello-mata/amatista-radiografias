# Amatista · Radiografías de modelos 3D

Escáner de archivos `.blend` con Blender 5.3 en modo headless. Para cada modelo genera una **ficha**
(contrato `amatista.ficha3d/2`): conteos antes y después de modificadores, topología con bmesh (quads, polos,
no-manifold, costuras), materiales y árboles de nodos con sus enlaces socket→socket, Geometry Nodes,
texturas y miniaturas en sólido y alambre.

Este repo solo contiene el escáner y el flujo de GitHub Actions que lo ejecuta en paralelo sobre el
catálogo de modelos **CC0 de [Poly Haven](https://polyhaven.com)**. Las fichas se publican como artefactos
del workflow; los modelos no se guardan en el repo.

## Uso

Actions → *Radiografías Poly Haven* → *Run workflow*:
- `partes`: trabajos en paralelo (máximo 20).
- `limite`: cuántos modelos pendientes procesar (0 = todos).

`hechos.txt` lista los modelos ya radiografiados, que se omiten.

## Créditos

Los modelos son de Poly Haven y sus autores, publicados bajo CC0. Cada ficha conserva autores, URL y licencia
en `procedencia`.
