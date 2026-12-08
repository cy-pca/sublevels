# sublevels

Direct Connect for the Ariadne stack: the NMDC (and later ADC) protocols, implemented from
public specifications as Ariadne documents and an `arisrvx` service.

- **Server.** A `sublevels` service that runs in an `arisrvx` host next to TX.WTF and the
  Ariadne conference rooms. It speaks the hub side of NMDC, so DC++ and the clients derived
  from it can connect. Native Ariadne clients reach the same hub over the arisrvx state plane.
- **Client.** The sublevels client: an Ariadne app, written as document components, that reaches
  sublevels hubs natively over arisrvx and ordinary NMDC hubs. It builds on
  [nicotina](https://github.com/cy-pca/nicotina)'s TX.WTF components (sign-in, profiles, DMs) and
  [cyprty](https://github.com/cy-pca/cyprty)'s conference components. nicotina itself stays a TX.WTF
  client only.
- **Extensions.** The conference suite's features (channels, calls, media, end-to-end
  encrypted messages) reach hub users. How much of this also goes over the NMDC wire is
  decided in the roadmap.

## Install

```bash
cvcpkg install sublevels
sublevels help
```

`sublevels` runs the conference relay, the NMDC/NMDCS hub, its HTTP API and (by default) TX.WTF
in one arisrvx process. See [server/README.md](server/README.md).

## Setting up a server

[docs/SERVER_SETUP.md](docs/SERVER_SETUP.md) brings up a public site from start to finish, as it
was done for thistledown.sublevels.net:

1. **The host:** a VM with a public name, ports 411, 4111, 2501, 80 and 443, a `sublevels` user,
   and the cvcpkg CLI.
2. **The certificate:** Let's Encrypt through Apache, and a deploy hook that gives the hub its copy.
3. **Install:** `sublevels` and `txwtf-full` (TX.WTF and its web app) from cvcpkg, with libcvc pinned. Never install into a
   running hub's prefix, and clear `__pycache__` after an upgrade.
4. **The database:** one PostgreSQL for the hub and TX.WTF, with a schema and role each (D17,
   [docs/DATABASE.md](docs/DATABASE.md)).
5. **TX.WTF, embedded:** its secrets in a root-only file, then `txwtf init-db --skip-root-user` and
   its Alembic migrations.
6. **The first admin:** register the operator's account at `https://HOST/app` **before announcing
   the site**. TX.WTF makes the first account its super-admin, and that account is the hub's `admin`
   when it signs in. For NMDC logins, `sublevels accounts add NICK --role admin`.
7. **The hub's unit and settings** ([docs/DEPLOY.md](docs/DEPLOY.md)).
8. **Apache:** the browser app at `/`, the hub list, the relay's WebSocket at `/relay-ws`, and
   TX.WTF for everything else.
9. **Then:** hub lists, mail for TX.WTF, backups, and checks from outside with a real client.

## Layout

| Path | What |
|---|---|
| [`spec/`](spec/README.md) | The protocol spec that implementers work from, with sources |
| [`server/`](server/README.md) | The `sublevels` Python package, its arisrvx launcher and server document, and their tests |
| `client/` | The client, as Ariadne documents: C1, the admin console (client/README.md) |
| `recipes/` | cvcpkg recipes, published under the cy-pca organisation |
| `docs/` | [Roadmap](docs/ROADMAP.md), [server setup](docs/SERVER_SETUP.md), [deployment](docs/DEPLOY.md) and design notes |

## License

MIT. See [LICENSE](LICENSE).
