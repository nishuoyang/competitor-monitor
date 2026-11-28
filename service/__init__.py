"""应用服务层：把巡检能力编排成可被 api/ 与 webapp/ 复用的用例。

依赖方向是单向的：``service`` 可以 import ``tools`` / ``storage`` / ``scheduler``，
但 ``api`` 只能 import ``service``，``service`` 不 import ``api`` 或 ``webapp``。
"""
