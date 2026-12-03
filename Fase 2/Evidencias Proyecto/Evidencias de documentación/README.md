# Evidencias de documentación

Documentación técnica de BeautyMatch CL. Todo está versionado en este repositorio; cada enlace abre el documento.

| Documento | Qué contiene |
|---|---|
| [README del proyecto](../../../README.md) | Descripción, alcance, arquitectura, tiendas y puesta en marcha |
| [API](../../../docs/api.md) | Cómo levantar la API (FastAPI) y usarla desde el frontend; respaldo y restauración de la base |
| [Corrida diaria](../../../docs/daily_run.md) | Recolección diaria de las 6 tiendas, programación y qué hacer si falla |
| [Guía de operación](../../../docs/OPERACION.md) | Qué corre solo, qué revisar cada día y qué hacer cuando algo falla |
| [Despliegue en Azure](../../../docs/deploy_azure.md) | Publicación de la API y de Match IA en Azure Container Apps |
| [Match IA](../../../docs/sommelier.md) | Asesor con IA (Gemini) que recomienda perfumes usando la API como herramientas |
| [Evaluación del emparejamiento](../../../docs/matching_evaluation.md) | Precisión medida contra pares revisados a mano |
| [Problemas conocidos de los datos](../../../docs/known_data_issues.md) | Casos de cada tienda y cómo se resolvieron |
| [Políticas de las tiendas](../../../docs/store_policies/README.md) | robots.txt y términos guardados para cada tienda |
| [Migraciones de la base](../../../database/) | Esquema SQL versionado (001 a 008) |
| [Pruebas automáticas](../../../tests/) | 961 pruebas con pytest |
| [Etiquetas humanas](../../../data/labeled/) | Pares revisados a mano para medir la precisión |

Guías del curso de esta fase: `2.4_GuiaEstudiante_Fase 2_DesarrolloProyecto APT.docx` y `2.6_GuiaEstudiante_Fase 2_Informe Final Proyecto APT.docx`, en la carpeta `Evidencias Grupales` de la Fase 2.

La captura `2026-10-08 Evaluación del emparejamiento (393 de 393).png` muestra la evaluación de precisión del 2 de octubre: 393 de 393 pares correctos entre Preunic, Maicao y Salcobrand.
