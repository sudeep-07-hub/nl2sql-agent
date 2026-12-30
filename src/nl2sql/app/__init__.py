"""Product layer (Release 1): database session, catalog store, query service.

The research engine (catalog / linker / prompts / agent / executor / evaluator)
lives one package up and is reused unchanged; this package only adds the
stateful, local-first application behaviour on top of it.
"""
