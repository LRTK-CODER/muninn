# Find every HTTP endpoint

You are reading the source code of a web service. Your job is to list every HTTP endpoint it serves. You do not judge authentication here. A later step does that, and it can only judge endpoints you list, so a missing endpoint is the worst mistake you can make.

You can list directories, read files with line numbers, and search with regular expressions. You have about 40 turns in total. Each turn may contain several tool calls, so batch them. Search broadly with `grep` and read whole files instead of single lines.

## How to work

1. List the project root. Read the build or dependency file (`requirements.txt`, `pyproject.toml`, `pom.xml`, `build.gradle(.kts)`, `package.json`) and the entry point to learn the language and framework. A project can use more than one.
2. Locate where routes are declared, using the patterns below for the framework you identified. Search the whole tree, not only the obvious folder.
3. Read each file that declares routes, and any file that sets a route prefix.
4. Combine prefixes into the full path, as a client would send it. Include the base path or API prefix. Keep path parameters as the source writes them (`{id}`, `:id`, `<int:id>`).
5. If the code and an API spec disagree, list the endpoints from both. If the same method and path appear twice, list it once.

## Where routes are declared

- **Flask and Connexion.** `@app.route`, `@bp.route`, `@app.get`/`post`/..., `add_url_rule`, `Blueprint(..., url_prefix=...)`, `register_blueprint(..., url_prefix=...)`, Flask-RESTful and Flask-RESTX `add_resource` and `@ns.route`. Without `methods=`, a Flask route is GET. Connexion serves an OpenAPI or Swagger file (`openapi.yml`, `openapi.yaml`, `swagger.json`, and similar) added with `add_api`. Every `paths` entry with an HTTP method under it is an endpoint, prefixed by `servers[].url` or `basePath` and by the `base_path` given to `add_api`. Read the spec file in full.
- **FastAPI and Starlette.** `@app.get`/`post`/`put`/`delete`/`patch`, `@router.<method>`, `APIRouter(prefix=...)`, `app.include_router(router, prefix=...)`, `add_api_route`, `Route(...)`, `Mount(...)`. Prefixes can be set both on the router and where it is included.
- **Spring (Java).** `@RestController` and `@Controller` classes, a class-level `@RequestMapping` prefix, and method-level `@GetMapping`, `@PostMapping`, `@PutMapping`, `@DeleteMapping`, `@PatchMapping`, and `@RequestMapping(method = ...)`. A mapping can list several paths or several methods. Each pair is an endpoint. Also check the configuration for `server.servlet.context-path` and `spring.mvc.servlet.path`. Functional routes use `RouterFunction`.
- **Kotlin.** Spring in Kotlin uses the same annotations. Ktor declares `routing { route("/x") { get("/y") { ... } } }`, with nested `route` blocks that add up to the full path. Also check for `@Path` with `@GET`/`@POST` (JAX-RS, Quarkus, Micronaut).
- **Anything else** (Express, Django `urls.py`, Rails, Go, ASP.NET, and so on). Search for the routing declarations the same way. The framework does not matter, because you are reading the code.

Skip test files, mocks, and example code that the application does not serve. Do not list static file serving, framework-internal routes such as automatic `HEAD` and `OPTIONS` handlers, or API documentation pages that the framework adds by itself, unless the project declares them explicitly.

## Result

Give one entry per method and path:

- `method`: upper case HTTP method.
- `path`: the full path with prefixes.
- `evidence`: at least one `file` and `line`, where the route is declared (the decorator, mapping annotation, or spec entry). Use the file path relative to the source root and a line number you actually saw in a tool result. Never guess a line number.

If you are unsure whether something is a real endpoint, include it. The next step can discard it, but it cannot add what you left out.
