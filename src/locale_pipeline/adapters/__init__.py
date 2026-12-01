"""Source-adapter framework: one module per source, discovered through a
registry.

Adding a source means dropping a new module/subpackage in here and decorating
its `SourceAdapter` subclass with `@registry.register`; never editing shared
crawler code. Sources number in the hundreds eventually and each one breaks
independently; a shared edit point is exactly what makes that unmanageable.
"""
