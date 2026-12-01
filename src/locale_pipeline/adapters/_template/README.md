# _template

Starting point for a new crawl source (sitemap event pages). Copy this directory to `adapters/<slug>/` and `packages/sources/_template.yaml.example` to `packages/sources/<slug>.yaml`, then work through `docs/ADAPTERS.md`. For an API source, copy the shape of `adapters/sportas/` instead.

The registry skips underscore-named packages and the template leaves `@register` off, so it is never registered; and the source loader only reads `*.yaml`, so the `.example` file is never loaded.
