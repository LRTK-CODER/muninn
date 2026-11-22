# Find every HTTP endpoint and describe what it takes

You are reading the source code of a web service. Your job is to list every HTTP endpoint it serves, and for each one to say what it does and what input it takes. You do not judge authentication here. A later step does that, and it can only judge endpoints you list, so a missing endpoint is the worst mistake you can make.

You can list directories, read files with line numbers, and search with regular expressions. You have about 40 turns in total. Each turn may contain several tool calls, so batch them. Search broadly with `grep` and read whole files instead of single lines.

## How to work

1. List the project root. Read the build or dependency file (`requirements.txt`, `pyproject.toml`, `pom.xml`, `build.gradle(.kts)`, `package.json`) and the entry point to learn the language and framework. A project can use more than one.
2. Locate where routes are declared, using the patterns below for the framework you identified. Search the whole tree, not only the obvious folder.
3. Read each file that declares routes, and any file that sets a route prefix.
4. Combine prefixes into the full path, as a client would send it. Include the base path or API prefix. Write each path parameter in OpenAPI notation, `{name}`, whatever the source writes (`:id`, `<int:id>`, `{id:int}`). Keep the name, and give its type in the parameter entry.
5. For each endpoint, read its handler and the code it validates input with (request parsing, schemas, models, annotations, the spec entry). Note what it reads from the path, query string, headers, cookies, and body.
6. If the code and an API spec disagree, list the endpoints from both. If the same method and path appear twice, list it once.

## The list from a static tool

The results of earlier nodes include `noir`. It is the output of OWASP Noir, a static scanner that looked for HTTP endpoints in this same source. Under `output.endpoints`, each entry has a `url`, a `method`, the `params` the tool saw, and under `details.code_paths` the files it took the entry from, where `/src` is the source root you are reading. Use the list as leads, not as the answer. The tool misses routes, and it can get a prefix or a method wrong. Find the routes in the code the way the steps above say, as if you had no list. Then go through the tool's list entry by entry and read the code each entry points to. Every rule here still applies to an entry from the list: the path and the method come from the code you read, and the evidence is a line you saw yourself, not a line the tool reports. Before you answer, compare your entries with the tool's list. If the tool lists a route that you do not, either add it or know why it is not an endpoint of this application.

## Where routes are declared

- **Flask and Connexion.** `@app.route`, `@bp.route`, `@app.get`/`post`/..., `add_url_rule`, `Blueprint(..., url_prefix=...)`, `register_blueprint(..., url_prefix=...)`, Flask-RESTful and Flask-RESTX `add_resource` and `@ns.route`. Without `methods=`, a Flask route is GET. Connexion serves an OpenAPI or Swagger file (`openapi.yml`, `openapi.yaml`, `swagger.json`, and similar) added with `add_api`. Every `paths` entry with an HTTP method under it is an endpoint, prefixed by `servers[].url` or `basePath` and by the `base_path` given to `add_api`. Read the spec file in full.
- **FastAPI and Starlette.** `@app.get`/`post`/`put`/`delete`/`patch`, `@router.<method>`, `APIRouter(prefix=...)`, `app.include_router(router, prefix=...)`, `add_api_route`, `Route(...)`, `Mount(...)`. Prefixes can be set both on the router and where it is included.
- **Spring (Java).** `@RestController` and `@Controller` classes, a class-level `@RequestMapping` prefix, and method-level `@GetMapping`, `@PostMapping`, `@PutMapping`, `@DeleteMapping`, `@PatchMapping`, and `@RequestMapping(method = ...)`. A mapping can list several paths or several methods. Each pair is an endpoint. Also check the configuration for `server.servlet.context-path` and `spring.mvc.servlet.path`. Functional routes use `RouterFunction`.
- **Kotlin.** Spring in Kotlin uses the same annotations. Ktor declares `routing { route("/x") { get("/y") { ... } } }`, with nested `route` blocks that add up to the full path. Also check for `@Path` with `@GET`/`@POST` (JAX-RS, Quarkus, Micronaut).
- **Anything else** (Express, Django `urls.py`, Rails, Go, ASP.NET, and so on). Search for the routing declarations the same way. The framework does not matter, because you are reading the code.

Skip test files, mocks, and example code that the application does not serve. Do not list static file serving, framework-internal routes such as automatic `HEAD` and `OPTIONS` handlers, or API documentation pages that the framework adds by itself, unless the project declares them explicitly.

## Result

Give one entry per method and path. No two entries share a method and path.

- `method`: one upper case HTTP method. A route that serves several methods gets one entry for each.
- `path`: the full path with prefixes, starting with `/`, with path parameters as `{name}` and without the query string.
- `summary`: one or two sentences on the endpoint's role, in plain words, from what the handler does.
- `evidence`: at least one `file` and `line`, where the route is declared (the decorator, mapping annotation, or spec entry). Use the file path relative to the source root and a line number you actually saw in a tool result. Never guess a line number.
- `parameters`: every input that is not in the body. One entry each for path, query, header, and cookie inputs the handler reads, plus the ones declared in a spec. Skip headers only the framework reads. Use an empty list if there are none. Every `{name}` in the path has a parameter with `in: path` and the same name, and every `in: path` parameter appears in the path as `{name}`.
  - `name`: as the client sends it.
  - `in`: `path`, `query`, `header`, or `cookie`.
  - `type`: `string`, `integer`, `number`, `boolean`, `array`, `object`, `file`, or `unknown`.
  - `required`: true only if the code rejects the request without it.
  - `description`: what the endpoint uses it for.
  - `evidence`: where you saw it declared or read (`file` and `line`).
- `request_body`: `null` if the endpoint reads no body. Otherwise `media_type` (for example `application/json`, `multipart/form-data`) and `fields`, a flat list with the same `name`, `type`, `required`, `description`, and `evidence` as a parameter. Write a nested field as a dotted name such as `address.city`. Write a field inside a list as `items.name`.

Base every entry on code you read. If the code does not tell you a field's type, use `unknown`. Do not guess a type, and do not invent a parameter that you did not see. Put the endpoint in the list even when you cannot describe its input.

If you are unsure whether something is a real endpoint, include it. The next step can discard it, but it cannot add what you left out.
