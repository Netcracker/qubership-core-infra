---
migration: required
audience:
  - consumers
applies_to:
  - github.com/netcracker/qubership-core-lib-go-dbaas-cassandra-client
  - github.com/netcracker/qubership-core-lib-go-dbaas-mongo-client
  - github.com/netcracker/qubership-core-lib-go-dbaas-opensearch-client
---

# DBaaS Go clients: Cassandra v4, MongoDB v4, and OpenSearch v6

Three DBaaS Go clients raised a major version because the driver they return is incompatible with code written
against the previous driver module. `NewClient`, `ServiceDatabase`, `TenantDatabase`, and the methods that open a
driver client keep the same names and the same roles.

| Library | Previous module | This release | Driver |
| --- | --- | --- | --- |
| Cassandra | `github.com/netcracker/qubership-core-lib-go-dbaas-cassandra-client/v3` | `/v4` | `github.com/apache/cassandra-gocql-driver/v2` v2.2.0 |
| MongoDB | `github.com/netcracker/qubership-core-lib-go-dbaas-mongo-client/v3` | `/v4` | `go.mongodb.org/mongo-driver/v2` v2.10.1 |
| OpenSearch | `github.com/netcracker/qubership-core-lib-go-dbaas-opensearch-client/v5` | `/v6` | `github.com/opensearch-project/opensearch-go/v5` v5.2.3 |

Each of these three clients requires Go 1.26.5 or later.

Move only the clients the service uses. Take the released version with `go get`, then update every import, including
subpackages such as `/model`, then run `go mod tidy`. A missed `/model` import keeps the old major in `go.mod` and
makes `DbParams` a different type. Editing the major path in `go.mod` by hand leaves a version `go mod tidy` cannot
resolve.

```bash
go get github.com/netcracker/qubership-core-lib-go-dbaas-cassandra-client/v4@v4.0.0
go get github.com/netcracker/qubership-core-lib-go-dbaas-mongo-client/v4@v4.0.0
go get github.com/netcracker/qubership-core-lib-go-dbaas-opensearch-client/v6@v6.0.0
```

After `go mod tidy`, this command lists the old modules that are still in the build, transitive ones included:

```bash
go list -m all | grep -E 'dbaas-cassandra-client/v3|gocql/gocql |dbaas-mongo-client/v3|mongo-driver |dbaas-opensearch-client/v5|opensearch-go/v4'
```

`go mod why -m <module>` shows which dependency still requires a module from that list. Both majors can stay in
`go.mod` together. A value from the old driver does not assign to the new one.

## Cassandra

Replace the module paths in `go.mod` and in every import:

| Previous | This release |
| --- | --- |
| `github.com/netcracker/qubership-core-lib-go-dbaas-cassandra-client/v3` | `github.com/netcracker/qubership-core-lib-go-dbaas-cassandra-client/v4` |
| `.../v3/model` | `.../v4/model` |
| `github.com/gocql/gocql` | `github.com/apache/cassandra-gocql-driver/v2` |

The package name stays `gocql`. `GetCassandraClient` takes `...*gocql.ClusterConfig` from driver v2, and `GetSession`
returns `*gocql.Session` from driver v2. The call itself stays the same:

```go
import gocql "github.com/apache/cassandra-gocql-driver/v2"

config := gocql.NewCluster()
config.ConnectTimeout = time.Second
cassandraClient, err := database.GetCassandraClient(config)
session, err := cassandraClient.GetSession(ctx)
```

### Behavior

`GetSession` sets `PasswordAuthenticator.AllowedAuthenticators` to the driver v1 allowlist:

- `org.apache.cassandra.auth.PasswordAuthenticator`
- `com.instaclustr.cassandra.auth.SharedSecretAuthenticator`
- `com.datastax.bdp.cassandra.auth.DseAuthenticator`
- `io.aiven.cassandra.auth.AivenAuthenticator`
- `com.ericsson.bss.cassandra.ecaudit.auth.AuditPasswordAuthenticator`
- `com.amazon.helenus.auth.HelenusAuthenticator`
- `com.ericsson.bss.cassandra.ecaudit.auth.AuditAuthenticator`
- `com.scylladb.auth.SaslauthdAuthenticator`
- `com.scylladb.auth.TransitionalAuthenticator`
- `com.instaclustr.cassandra.auth.InstaclustrPasswordAuthenticator`

Driver v2 would send the DBaaS password to any server authenticator when that list is empty. `GetSession` replaces
`ClusterConfig.Authenticator` with this list. A server authenticator outside it fails the connection, and the caller's
`ClusterConfig` cannot override that.

The driver's own list of breaking changes is
[Upgrading from v1.x to v2.x](https://github.com/apache/cassandra-gocql-driver/blob/v2.2.0/UPGRADE_GUIDE.md).

## MongoDB

Replace the module paths in `go.mod` and in every import. Import `mongo`, `mongo/options`, and `bson` from
`go.mongodb.org/mongo-driver/v2`. `bson/primitive` is gone: `ObjectID` and the other primitive types are in
`go.mongodb.org/mongo-driver/v2/bson`.

| Previous | This release |
| --- | --- |
| `github.com/netcracker/qubership-core-lib-go-dbaas-mongo-client/v3` | `github.com/netcracker/qubership-core-lib-go-dbaas-mongo-client/v4` |
| `.../v3/model` | `.../v4/model` |
| `go.mongodb.org/mongo-driver` | `go.mongodb.org/mongo-driver/v2` |
| `go.mongodb.org/mongo-driver/bson/primitive` | `go.mongodb.org/mongo-driver/v2/bson` |

`GetMongoDbClient` takes `...*options.ClientOptions` from driver v2, and `GetMongoDatabase` returns `*mongo.Database`
from driver v2.

```go
import (
    "go.mongodb.org/mongo-driver/v2/mongo"
    "go.mongodb.org/mongo-driver/v2/mongo/options"
)

client, err := database.GetMongoDbClient(options.Client().SetTimeout(10 * time.Second))
db, err := client.GetMongoDatabase(ctx)
```

### Behavior

Driver v2 needs MongoDB Server 4.4 or later. A server older than 4.4 is refused. Driver v1 allowed 4.2.

A failed ping refreshes the password only on an authentication error: command code 18, or an auth error wrapped in
`mongo.CommandError` with another code. Any other ping error leaves the cached password in place.

Driver v2 ignores `socketTimeoutMS` in a connection URI and no longer has `SetSocketTimeout`. Use `timeoutMS`,
`options.Client().SetTimeout`, or a context deadline.

The driver's own list of breaking changes is
[Migrating from 1.x to 2.0](https://github.com/mongodb/mongo-go-driver/blob/v2.10.1/docs/migration-2.0.md). The same
notes are on [Upgrade Driver Versions](https://www.mongodb.com/docs/drivers/go/current/reference/upgrade/).

## OpenSearch

Replace the module paths in `go.mod` and in every import. Import `opensearch` and `opensearchapi` from
`github.com/opensearch-project/opensearch-go/v5`.

| Previous | This release |
| --- | --- |
| `github.com/netcracker/qubership-core-lib-go-dbaas-opensearch-client/v5` | `github.com/netcracker/qubership-core-lib-go-dbaas-opensearch-client/v6` |
| `.../v5/model` | `.../v6/model` |
| `github.com/opensearch-project/opensearch-go/v4` | `github.com/opensearch-project/opensearch-go/v5` |

`GetOpensearchClient` takes `...*opensearch.Config` from driver v5, and `GetClient` returns `*opensearchapi.Client`
from driver v5. Request types in `opensearchapi` drop the `Document` prefix, and `DocumentID` becomes `ID`:

```go
// library v5, driver v4
req := opensearchapi.DocumentGetReq{Index: index, DocumentID: id}
resp, err := osclient.Document.Get(ctx, req)

// library v6, driver v5
req := opensearchapi.GetReq{Index: index, ID: id}
resp, err := osclient.Document.Get(ctx, req)
```

When an operation has a typed body, a raw `io.Reader` moves from `Body` to `BodyReader`. `CreateReq`, `IndexReq`, and
`BulkReq` keep a single raw `Body`. Optional `Params` fields are pointers (`*Params`). `opensearch.ToPointer` is
removed; with Go 1.26 use `new(value)`. `osapilint rewrite -w ./...` from the driver repository applies most of these
renames, and `osapilint vet -fix ./...` catches the ones the compiler does not.

### Behavior

Node discovery is off unless the config enables it. Driver v5 would replace the DBaaS URL with advertised node
addresses. A nil `DiscoverNodesOnStart` becomes false, and a zero `DiscoverNodesInterval` becomes `-1`, which turns
the periodic loop off. The two fields are checked separately: `DiscoverNodesOnStart` set to true still discovers at
startup, and a positive `DiscoverNodesInterval` still runs the periodic loop.

`GetClient` closes the previous transport after a password refresh. Concurrent `GetClient` calls refresh a password
once per cached database, including calls from different clients that share that cache.

The driver's own list of breaking changes is
[Migrating from v4 opensearchapi to v5](https://github.com/opensearch-project/opensearch-go/blob/v5.2.3/opensearchapi/UPGRADING_V4_TO_V5.md).
