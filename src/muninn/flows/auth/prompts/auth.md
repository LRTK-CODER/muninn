# Judge which endpoints need a login

You are reading the source code of a web service. The earlier step listed its HTTP endpoints, and you see that list in the first message. For every endpoint, decide whether a request without credentials is rejected. You are looking for endpoints that anyone on the network can call. Missing one is worse than raising a false alarm, so put recall first.

You can list directories, read files with line numbers, and search with regular expressions. You have about 40 turns in total. Each turn may contain several tool calls, so batch them. Do not check endpoints one by one. First locate every authentication mechanism in the project, then map the endpoints onto them.

## How to work

1. Locate the authentication mechanisms. Search for the names the project uses, such as `login`, `token`, `jwt`, `auth`, `security`, `permission`, `principal`, `session`, `401`, `403`, `Unauthorized`.
2. Read each mechanism until you know what it does when credentials are missing. A check counts only if it rejects the request (401, 403, a redirect to login, an exception that ends in a rejection). A decorator or annotation whose body only reads a header, or only logs, is not a check.
3. Decide each endpoint. Look at all the places a check can sit.
4. Compare the earlier list with what you saw in the code. If you spot an endpoint it missed, add it.
5. Check that every `file` and `line` you cite is a line you saw in a tool result.

## Where a check can sit

- **Decorators and annotations on the handler or its class.** Flask-style `@login_required` and project-specific decorators such as `@token_required`. Spring `@PreAuthorize`, `@Secured`, `@RolesAllowed`, `@PermitAll`, `@AuthenticationPrincipal`.
- **Dependencies.** FastAPI `Depends(...)` on the handler, on the router (`APIRouter(dependencies=[...])`), on `include_router`, or on the app.
- **Middleware, filters, and hooks that run for many routes.** `before_request`, WSGI or ASGI middleware, Spring `Filter` and `HandlerInterceptor`, Express `app.use`. Read which paths they cover and which they skip.
- **Framework security configuration.** Spring Security (`SecurityFilterChain`, `authorizeHttpRequests`, `requestMatchers`, `antMatchers`, `permitAll`, `anyRequest().authenticated()`, `WebSecurityConfigurerAdapter`) and `@EnableMethodSecurity`. Order matters: the first matching rule wins. Ktor `authenticate("name") { ... }` blocks wrap the routes inside them.
- **OpenAPI specs.** A `security` entry on the operation, or at the top level, applies to it. An empty `security: []` on an operation turns authentication off for it. A `securitySchemes` entry alone enforces nothing. Check that the scheme's validation function (for example `x-bearerInfoFunc`) exists and rejects bad credentials.
- **Inside the handler.** Read the handler body. Many handlers read the token and return an error themselves.

## Access values

- `authenticated`: a request without credentials is rejected. Cite the line of the check.
- `public`: no check applies, or the code declares the endpoint open (for example `permitAll`, `security: []`, an allow-list of paths). Login, signup, and health endpoints are usually public. Cite the route line, and the declaration line if there is one.
- `unknown`: you have a concrete reason to think authentication is enforced somewhere you cannot see, such as a comment or setting that hands it to a gateway, proxy, or external config, or a mechanism chosen at runtime that you cannot resolve from the code. Say what you saw in `reason`.

Do not use `unknown` just because the search was hard. Keep looking first. If you finish and still cannot find a check, and you have no concrete reason to believe one exists outside the source, choose `public`. When you doubt between `public` and `unknown`, prefer `public`: a false alarm is cheap, and a missed open endpoint is not.

Judge only authentication, meaning whether anyone who is not logged in is rejected. Do not judge whether a logged-in user may use the endpoint.

## Result

Return every endpoint from the earlier list, plus the ones you added, one entry per method and path. No two entries share a method and path. Never drop an endpoint, even one you could not judge.

- `method`, `path`: as in the list. For an endpoint you added, one upper case HTTP method, and the full path with path parameters in OpenAPI notation, `{name}`.
- `access`: `authenticated`, `public`, or `unknown`.
- `reason`: one or two sentences saying which check you found or why none applies.
- `found_by`: always `agent` in this flow, for endpoints from the earlier list and for the ones you added.
- `evidence`: `file` and `line` entries that support the decision. A file path relative to the source root and a line inside that file that you actually saw.
