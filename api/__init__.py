"""对外 REST 服务（``/v1``）的传输层。

与 ``webapp/`` 的 console 应用相互独立：console 的 ``/api/*`` 服务于自家
Jinja2 页面，这里的 ``/v1/*`` 服务于任何调用方。

分层纪律：本包**只能** import ``service/``，不 import ``tools`` / ``storage`` /
``scheduler``（由 ``tests/test_api_layer_boundary.py`` 守住）。
"""
