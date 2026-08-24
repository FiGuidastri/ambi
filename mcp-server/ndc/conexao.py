"""Conexão do NDC — reusa a do ERP (mesmo servidor MySQL, outros schemas).

Os dados da Nata do Campo vivem no MESMO MySQL do Hostgator que a camada gold
do ERP, em dois schemas separados:

    dw_amb           — data warehouse do NDC (views gold_*, alimentadas por
                       tabelas bronze_* do próprio ETL do NDC)
    crm_natadocampo  — CRM transacional do NDC (views vw_*)

Por isso não há credencial nem pool próprios: o `obter_cursor()` do `erp` já
abre uma conexão por operação com o usuário read-only `ambi_ro`, que recebeu
GRANT SELECT nesses dois schemas. As consultas do repositório NDC qualificam o
schema no FROM (`dw_amb.gold_...`), já que o `database` default da conexão é o
`wwgrup_lakehouse_gold`.

Este módulo existe como ponto de extensão: se algum dia o NDC migrar para outro
servidor, basta trocar aqui por um `obter_cursor` próprio (com NDC_MYSQL_* no
.env) sem tocar no repositório.
"""

from erp.conexao import obter_cursor  # noqa: F401  (re-export proposital)

# Schemas. São identificadores SQL (não podem ser parametrizados com %s), então
# ficam como constantes do módulo — nunca vêm de input do modelo/usuário.
SCHEMA_DW = "dw_amb"
SCHEMA_CRM = "crm_natadocampo"

__all__ = ["obter_cursor", "SCHEMA_DW", "SCHEMA_CRM"]
