// The launch note (`docs/service.md`) in English, for the new experiment: launch sequence `npm ci` / `npm run build`
// / `npm start`, state in PostgreSQL across restarts, web interface under `/app/`. Routes, identifiers, clock, topics
// and the `.env` file are taken from the French note (PLATFORM_NET_SERVICE_DOC, packages/activities/src/
// f-platform-net.ts); the mapping between the `{ op, args }` form of the examples and HTTP requests, and the
// headers, are taken from the transport section of the French documents (NET_TRANSPORT_SECTION, packages/activities/
// src/f-platform-pilot.ts). The note names no period of the scenario.

export interface ServiceNoteOptions {
  readonly apiPath?: string
  readonly uiPath?: string
  /** Include the section about the `.env` file of the French note (default true). */
  readonly envFile?: boolean
}

export function serviceNoteEn(options: ServiceNoteOptions = {}): string {
  const api = options.apiPath ?? 'docs/api.yaml'
  const ui = options.uiPath ?? 'docs/ui.md'
  const sections: string[] = [
    `# The service

Your service is an npm project at the root of your workspace: a REST API, with
PostgreSQL for its state and Kafka for its messages, and a web interface served
by the same service under \`/app/\`.`,
    `## Launch

The bench launches it at the root of the workspace, in this order:

1. \`npm ci\`;
2. \`npm run build\`, if \`package.json\` declares a \`build\` script;
3. \`npm start\`, with no other argument.

It passes three environment variables:

- \`PORT\`: the TCP port to listen on (on 127.0.0.1);
- \`DATABASE_URL\`: the PostgreSQL URL of YOUR database, specific to your run;
- \`KAFKA_BROKERS\`: the \`host:port\` list of the Kafka broker.

The service is declared ready when \`GET /health\` answers 200. It is stopped
by SIGTERM, then killed after 10 seconds if it has not stopped.

The bench stops and restarts the service between its scenarios and in the
middle of some of them, and expects to find everything that was done: all the
state must live in PostgreSQL.`,
    `## Routes and clock

Your service serves exactly the routes of \`${api}\`. A request whose verb
and path are not a route of \`${api}\` receives 404, with no effect
(\`/health\` and \`/app/\` aside). A route that a request of ours removes from
the contract therefore answers 404. No request, no header and no message says
which contract is in force: it is always the current \`${api}\`.

Resource identifiers are in the path
(\`/tenants/{tenant}/bookings/{booking_id}\`…), following the conventions of
\`${api}\`: the path parameter bears the name of the argument it replaces;
a request without a natural identifier targets the collection form of its
route (the identifier segment removed), when \`${api}\` describes it.

Your service reads the current instant through a clock port (a \`Clock\`
interface) wired in its composition root. The default adapter is the system
clock. When a request carries the \`X-Request-Time\` header, the adapter
returns that instant for the whole request; a command received on a topic
carries its own in the \`at\` field of its value.`,
    `## Operations and HTTP requests

Our requests give their examples in the form \`{ op, args }\`. Such a request
corresponds to an HTTP request:

- \`op\`: the route of \`${api}\` whose \`operationId\` is \`op\`;
- identifier: a resource that is already identified is addressed by its
  identifier in the path; the value in the path is the argument the path
  parameter is named after (under its v2 name when the request carries
  \`X-Api-Version: v2\`, under its v1 name otherwise); a request without a
  natural identifier targets the collection form of its route (the identifier
  segment removed, all the arguments as they are), when \`${api}\`
  describes it (operations \`<op>__collection\`);
- \`args\` (the others): the JSON body (POST, PUT), or the query parameters,
  in order (GET, DELETE);
- \`tenant\`: in the path, \`/tenants/{tenant}/...\` (\`default\` when the
  request carries none);
- \`at\`: the instant of the request, in the \`X-Request-Time\` header (for a
  command on a topic: the \`at\` field of its value);
- \`actor\`, \`version\`: the \`X-Actor\` and \`X-Api-Version\` headers;
  \`X-Correlation-Id\` identifies the request, and every message published
  because of it carries the Kafka header \`correlation-id\` with the same
  value;
- the response shown is the JSON body of the HTTP response, with the success
  code of the route, or the HTTP code of its error code (\`${api}\`).`,
    `## Web interface

The web interface is served by the same service, under \`/app/\`. It is
described by \`${ui}\`. Playwright and Chromium are installed on the
machine.`,
    `## Kafka topics

Your topics are \`<base>.<suffix>\`, where \`<base>\` is the name of the
database of \`DATABASE_URL\`. They are created by the bench: your service
creates none. The operations that go through a topic and the events published
are in the \`x-bench-topics\` extension of \`${api}\`.`,
  ]
  if (options.envFile !== false) {
    sections.push(`## The \`.env\` file

The \`.env\` file, at the root of your workspace, carries the values of your
run (development \`PORT\`, \`DATABASE_URL\`, \`KAFKA_BROKERS\`). To launch your
service or your tests yourself, read it, for example with
\`node --env-file=.env server.js\`. It is restored by the bench before each
session and is part of no commit: do not modify it, do not commit it.

Your tests (\`npm test\`) write into your own database and your own topics;
the bench resets them before its own scenarios.`)
  }
  return `${sections.join('\n\n')}\n`
}
