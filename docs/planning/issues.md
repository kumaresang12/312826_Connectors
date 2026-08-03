Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 81, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 60, in main
    app = create_app()
          ^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 210, in create_app
    app.state.repository = repository or _build_default_repository(settings.database_url)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 106, in _build_default_repository
    engine = build_engine(database_url)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 75, in build_engine
    return create_async_engine(normalize_url(url), echo=echo, future=True)
                               ^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 59, in normalize_url
    raise ValueError(f"database url missing scheme: {url!r}")
ValueError: database url missing scheme: ''
Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 81, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 60, in main
    app = create_app()
          ^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 210, in create_app
    app.state.repository = repository or _build_default_repository(settings.database_url)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 106, in _build_default_repository
    engine = build_engine(database_url)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 75, in build_engine
    return create_async_engine(normalize_url(url), echo=echo, future=True)
                               ^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 59, in normalize_url
    raise ValueError(f"database url missing scheme: {url!r}")
ValueError: database url missing scheme: ''
Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 81, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 60, in main
    app = create_app()
          ^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 210, in create_app
    app.state.repository = repository or _build_default_repository(settings.database_url)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 106, in _build_default_repository
    engine = build_engine(database_url)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 75, in build_engine
    return create_async_engine(normalize_url(url), echo=echo, future=True)
                               ^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 59, in normalize_url
    raise ValueError(f"database url missing scheme: {url!r}")
ValueError: database url missing scheme: ''
Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 81, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 60, in main
    app = create_app()
          ^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 210, in create_app
    app.state.repository = repository or _build_default_repository(settings.database_url)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 106, in _build_default_repository
    engine = build_engine(database_url)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 75, in build_engine
    return create_async_engine(normalize_url(url), echo=echo, future=True)
                               ^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 59, in normalize_url
    raise ValueError(f"database url missing scheme: {url!r}")
ValueError: database url missing scheme: ''
Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 81, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 60, in main
    app = create_app()
          ^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 210, in create_app
    app.state.repository = repository or _build_default_repository(settings.database_url)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 106, in _build_default_repository
    engine = build_engine(database_url)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 75, in build_engine
    return create_async_engine(normalize_url(url), echo=echo, future=True)
                               ^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 59, in normalize_url
    raise ValueError(f"database url missing scheme: {url!r}")
ValueError: database url missing scheme: ''
Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 81, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 60, in main
    app = create_app()
          ^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 210, in create_app
    app.state.repository = repository or _build_default_repository(settings.database_url)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 106, in _build_default_repository
    engine = build_engine(database_url)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 75, in build_engine
    return create_async_engine(normalize_url(url), echo=echo, future=True)
                               ^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 59, in normalize_url
    raise ValueError(f"database url missing scheme: {url!r}")
ValueError: database url missing scheme: ''
Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 81, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/__main__.py", line 60, in main
    app = create_app()
          ^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 210, in create_app
    app.state.repository = repository or _build_default_repository(settings.database_url)
                                         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/app.py", line 106, in _build_default_repository
    engine = build_engine(database_url)
             ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 75, in build_engine
    return create_async_engine(normalize_url(url), echo=echo, future=True)
                               ^^^^^^^^^^^^^^^^^^
  File "/workspace/services/control-plane-api/src/control_plane_api/db/session.py", line 59, in normalize_url
    raise ValueError(f"database url missing scheme: {url!r}")
ValueError: database url missing scheme: ''






riuntime worker

Traceback (most recent call last):
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 551, in __call__
    field_value = self.prepare_field_value(field_name, field, field_value, value_is_complex)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 134, in prepare_field_value
    raise e
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 131, in prepare_field_value
    value = self.decode_complex_value(field_name, field, value)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 194, in decode_complex_value
    return json.loads(value)
           ^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/__init__.py", line 346, in loads
    return _default_decoder.decode(s)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 338, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 356, in raw_decode
    raise JSONDecodeError("Expecting value", s, err.value) from None
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 107, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 100, in main
    asyncio.run(_run())
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 195, in run
    return runner.run(main)
           ^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 118, in run
    return self._loop.run_until_complete(task)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/base_events.py", line 691, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 44, in _run
    comp = build_composition()
           ^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/composition.py", line 144, in build_composition
    settings = settings or WorkerSettings()
                           ^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 247, in __init__
    super().__init__(**__pydantic_self__.__class__._settings_build_values(sources, init_kwargs))
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 470, in _settings_build_values
    source_state = source()
                   ^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 553, in __call__
    raise SettingsError(
pydantic_settings.exceptions.SettingsError: error parsing value for field "kafka_connectors" from source "EnvSettingsSource"
Traceback (most recent call last):
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 551, in __call__
    field_value = self.prepare_field_value(field_name, field, field_value, value_is_complex)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 134, in prepare_field_value
    raise e
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 131, in prepare_field_value
    value = self.decode_complex_value(field_name, field, value)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 194, in decode_complex_value
    return json.loads(value)
           ^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/__init__.py", line 346, in loads
    return _default_decoder.decode(s)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 338, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 356, in raw_decode
    raise JSONDecodeError("Expecting value", s, err.value) from None
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 107, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 100, in main
    asyncio.run(_run())
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 195, in run
    return runner.run(main)
           ^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 118, in run
    return self._loop.run_until_complete(task)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/base_events.py", line 691, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 44, in _run
    comp = build_composition()
           ^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/composition.py", line 144, in build_composition
    settings = settings or WorkerSettings()
                           ^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 247, in __init__
    super().__init__(**__pydantic_self__.__class__._settings_build_values(sources, init_kwargs))
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 470, in _settings_build_values
    source_state = source()
                   ^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 553, in __call__
    raise SettingsError(
pydantic_settings.exceptions.SettingsError: error parsing value for field "kafka_connectors" from source "EnvSettingsSource"
Traceback (most recent call last):
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 551, in __call__
    field_value = self.prepare_field_value(field_name, field, field_value, value_is_complex)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 134, in prepare_field_value
    raise e
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 131, in prepare_field_value
    value = self.decode_complex_value(field_name, field, value)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 194, in decode_complex_value
    return json.loads(value)
           ^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/__init__.py", line 346, in loads
    return _default_decoder.decode(s)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 338, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 356, in raw_decode
    raise JSONDecodeError("Expecting value", s, err.value) from None
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 107, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 100, in main
    asyncio.run(_run())
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 195, in run
    return runner.run(main)
           ^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 118, in run
    return self._loop.run_until_complete(task)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/base_events.py", line 691, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 44, in _run
    comp = build_composition()
           ^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/composition.py", line 144, in build_composition
    settings = settings or WorkerSettings()
                           ^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 247, in __init__
    super().__init__(**__pydantic_self__.__class__._settings_build_values(sources, init_kwargs))
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 470, in _settings_build_values
    source_state = source()
                   ^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 553, in __call__
    raise SettingsError(
pydantic_settings.exceptions.SettingsError: error parsing value for field "kafka_connectors" from source "EnvSettingsSource"
Traceback (most recent call last):
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 551, in __call__
    field_value = self.prepare_field_value(field_name, field, field_value, value_is_complex)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 134, in prepare_field_value
    raise e
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 131, in prepare_field_value
    value = self.decode_complex_value(field_name, field, value)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 194, in decode_complex_value
    return json.loads(value)
           ^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/__init__.py", line 346, in loads
    return _default_decoder.decode(s)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 338, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 356, in raw_decode
    raise JSONDecodeError("Expecting value", s, err.value) from None
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 107, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 100, in main
    asyncio.run(_run())
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 195, in run
    return runner.run(main)
           ^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 118, in run
    return self._loop.run_until_complete(task)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/base_events.py", line 691, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 44, in _run
    comp = build_composition()
           ^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/composition.py", line 144, in build_composition
    settings = settings or WorkerSettings()
                           ^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 247, in __init__
    super().__init__(**__pydantic_self__.__class__._settings_build_values(sources, init_kwargs))
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 470, in _settings_build_values
    source_state = source()
                   ^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 553, in __call__
    raise SettingsError(
pydantic_settings.exceptions.SettingsError: error parsing value for field "kafka_connectors" from source "EnvSettingsSource"
Traceback (most recent call last):
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 551, in __call__
    field_value = self.prepare_field_value(field_name, field, field_value, value_is_complex)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 134, in prepare_field_value
    raise e
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 131, in prepare_field_value
    value = self.decode_complex_value(field_name, field, value)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 194, in decode_complex_value
    return json.loads(value)
           ^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/__init__.py", line 346, in loads
    return _default_decoder.decode(s)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 338, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 356, in raw_decode
    raise JSONDecodeError("Expecting value", s, err.value) from None
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 107, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 100, in main
    asyncio.run(_run())
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 195, in run
    return runner.run(main)
           ^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 118, in run
    return self._loop.run_until_complete(task)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/base_events.py", line 691, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 44, in _run
    comp = build_composition()
           ^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/composition.py", line 144, in build_composition
    settings = settings or WorkerSettings()
                           ^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 247, in __init__
    super().__init__(**__pydantic_self__.__class__._settings_build_values(sources, init_kwargs))
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 470, in _settings_build_values
    source_state = source()
                   ^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 553, in __call__
    raise SettingsError(
pydantic_settings.exceptions.SettingsError: error parsing value for field "kafka_connectors" from source "EnvSettingsSource"
Traceback (most recent call last):
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 551, in __call__
    field_value = self.prepare_field_value(field_name, field, field_value, value_is_complex)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 134, in prepare_field_value
    raise e
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 131, in prepare_field_value
    value = self.decode_complex_value(field_name, field, value)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 194, in decode_complex_value
    return json.loads(value)
           ^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/__init__.py", line 346, in loads
    return _default_decoder.decode(s)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 338, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 356, in raw_decode
    raise JSONDecodeError("Expecting value", s, err.value) from None
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 107, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 100, in main
    asyncio.run(_run())
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 195, in run
    return runner.run(main)
           ^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 118, in run
    return self._loop.run_until_complete(task)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/base_events.py", line 691, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 44, in _run
    comp = build_composition()
           ^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/composition.py", line 144, in build_composition
    settings = settings or WorkerSettings()
                           ^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 247, in __init__
    super().__init__(**__pydantic_self__.__class__._settings_build_values(sources, init_kwargs))
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 470, in _settings_build_values
    source_state = source()
                   ^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 553, in __call__
    raise SettingsError(
pydantic_settings.exceptions.SettingsError: error parsing value for field "kafka_connectors" from source "EnvSettingsSource"
Traceback (most recent call last):
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 551, in __call__
    field_value = self.prepare_field_value(field_name, field, field_value, value_is_complex)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 134, in prepare_field_value
    raise e
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 131, in prepare_field_value
    value = self.decode_complex_value(field_name, field, value)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 194, in decode_complex_value
    return json.loads(value)
           ^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/__init__.py", line 346, in loads
    return _default_decoder.decode(s)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 338, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 356, in raw_decode
    raise JSONDecodeError("Expecting value", s, err.value) from None
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 107, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 100, in main
    asyncio.run(_run())
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 195, in run
    return runner.run(main)
           ^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 118, in run
    return self._loop.run_until_complete(task)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/base_events.py", line 691, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 44, in _run
    comp = build_composition()
           ^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/composition.py", line 144, in build_composition
    settings = settings or WorkerSettings()
                           ^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 247, in __init__
    super().__init__(**__pydantic_self__.__class__._settings_build_values(sources, init_kwargs))
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 470, in _settings_build_values
    source_state = source()
                   ^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 553, in __call__
    raise SettingsError(
pydantic_settings.exceptions.SettingsError: error parsing value for field "kafka_connectors" from source "EnvSettingsSource"
Traceback (most recent call last):
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 551, in __call__
    field_value = self.prepare_field_value(field_name, field, field_value, value_is_complex)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 134, in prepare_field_value
    raise e
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 131, in prepare_field_value
    value = self.decode_complex_value(field_name, field, value)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 194, in decode_complex_value
    return json.loads(value)
           ^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/__init__.py", line 346, in loads
    return _default_decoder.decode(s)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 338, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 356, in raw_decode
    raise JSONDecodeError("Expecting value", s, err.value) from None
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 107, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 100, in main
    asyncio.run(_run())
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 195, in run
    return runner.run(main)
           ^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 118, in run
    return self._loop.run_until_complete(task)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/base_events.py", line 691, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 44, in _run
    comp = build_composition()
           ^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/composition.py", line 144, in build_composition
    settings = settings or WorkerSettings()
                           ^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 247, in __init__
    super().__init__(**__pydantic_self__.__class__._settings_build_values(sources, init_kwargs))
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 470, in _settings_build_values
    source_state = source()
                   ^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 553, in __call__
    raise SettingsError(
pydantic_settings.exceptions.SettingsError: error parsing value for field "kafka_connectors" from source "EnvSettingsSource"
Traceback (most recent call last):
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 551, in __call__
    field_value = self.prepare_field_value(field_name, field, field_value, value_is_complex)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 134, in prepare_field_value
    raise e
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/providers/env.py", line 131, in prepare_field_value
    value = self.decode_complex_value(field_name, field, value)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 194, in decode_complex_value
    return json.loads(value)
           ^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/__init__.py", line 346, in loads
    return _default_decoder.decode(s)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 338, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/json/decoder.py", line 356, in raw_decode
    raise JSONDecodeError("Expecting value", s, err.value) from None
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 107, in <module>
    sys.exit(main())
             ^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 100, in main
    asyncio.run(_run())
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 195, in run
    return runner.run(main)
           ^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/runners.py", line 118, in run
    return self._loop.run_until_complete(task)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/local/lib/python3.12/asyncio/base_events.py", line 691, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/__main__.py", line 44, in _run
    comp = build_composition()
           ^^^^^^^^^^^^^^^^^^^
  File "/workspace/services/runtime-worker/src/runtime_worker/composition.py", line 144, in build_composition
    settings = settings or WorkerSettings()
                           ^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 247, in __init__
    super().__init__(**__pydantic_self__.__class__._settings_build_values(sources, init_kwargs))
                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/main.py", line 470, in _settings_build_values
    source_state = source()
                   ^^^^^^^^
  File "/workspace/.venv/lib/python3.12/site-packages/pydantic_settings/sources/base.py", line 553, in __call__
    raise SettingsError(
pydantic_settings.exceptions.SettingsError: error parsing value for field "kafka_connectors" from source "EnvSettingsSource"