# Installing ARGUS Connect

Written for LNF's `k8sda` cluster; elsewhere, make a values file of your own from `charts/argus-connect/values.yaml`.
Installing takes seven steps. **Until step 6 nothing changes for anybody**, and step 6 concerns only the beamline you do it for.

You need Kubernetes 1.27 or later, `kubectl` with administrator rights on it, and somebody who administers Keycloak.

| It uses | On k8sda |
|---|---|
| Keycloak's `epik8s` realm, reached inside the cluster | `keycloak.keycloak.svc.cluster.local:8080` |
| The shared nginx and its wildcard certificate | `argus-connect.k8sda.lnf.infn.it` |
| A volume that several nodes can write, for attachments | `nfs20t`, 20 GB |
| A volume for PostgreSQL | `local-path-retain`, 10 GB, on one node |
| Memory | about 250 MB in all when quiet |

It talks to nothing else: no internet, no EPICS, no alarm server.

## 1. The repository and the image

The repository is `infn-epics/argus-connect` on GitHub, and a tag there builds the image:

```sh
git tag v0.1.0 && git push origin v0.1.0      # .github/workflows/release.yml: tests, then ghcr.io/infn-epics/argus-connect:0.1.0
```

Or build it by hand, for the cluster's processors:

```sh
docker build --platform linux/amd64 --build-arg CONNECT_VERSION=0.1.0 -t <registry>/argus-connect:0.1.0 backend
docker push <registry>/argus-connect:0.1.0
```

`charts/argus-connect/values-k8sda.yaml` says which image runs: `image.repository` and `image.tag`. A new package on ghcr.io is
private: make it public, or create a pull Secret in the namespace and name it in `image.pullSecrets`.

## 2. The role for announcements

The realm in epik8s-platform has the new role `connect.broadcast`, but Keycloak reads that file only when it creates the realm.
In the running one it is added once. The command asks for an administrator's name and password (those in the pod's own settings
are the first installation's, and may have been changed since):

```sh
kubectl -n keycloak exec -it deploy/keycloak -- sh -c '
trap "rm -f /tmp/kcadm.config" EXIT
K="/opt/keycloak/bin/kcadm.sh"; C="--config /tmp/kcadm.config"
printf "Keycloak administrator: "; read -r WHO
$K config credentials $C --server http://localhost:8080 --realm master --user "$WHO" &&
$K create roles $C -r epik8s -s name=connect.broadcast -s "description=Publish announcements to a beamline in ARGUS Connect." &&
$K add-roles $C -r epik8s --rname epik8s-expert --rolename connect.broadcast &&
$K get-roles $C -r epik8s --rname epik8s-expert --fields name --format csv --noquotes'
```

The last line lists what an expert has, `connect.broadcast` included. Administrators have it through expert.

| Role | In Connect |
|---|---|
| viewer (`pv.read`) | Reads and writes in the channels of their beamlines and of the facility |
| operator (`argus.use`) | Also asks ARGUS, with `@argus` in a message |
| expert (`connect.broadcast`) | Also publishes announcements to their beamlines |
| admin (`platform.admin`) | Every beamline, announcements to the whole facility, services, the audit log |
| none, or no beamline | Nothing |

## 3. The namespace and its Secret

```sh
kubectl create namespace argus-connect
kubectl label namespace argus-connect pod-security.kubernetes.io/enforce=restricted

PW=$(openssl rand -hex 24)
kubectl -n argus-connect create secret generic argus-connect-secrets \
  --from-literal=postgres-password="$PW" \
  --from-literal=database-url="postgresql://connect:$PW@argus-connect-postgres:5432/connect" \
  --from-literal=token-pepper="$(openssl rand -hex 32)"
unset PW
```

For `@argus`, copy there the key of the language model's gateway, which the platform already has. Nothing is printed:

```sh
kubectl -n argus-connect patch secret argus-connect-secrets --type=merge -p \
  "{\"data\":{\"argus-key\":\"$(kubectl -n ai-platform get secret argus-librechat-credentials -o jsonpath='{.data.AIGW_90_API_KEY}')\"}}"
```

Without it Connect works, and ARGUS answers that its model is not available. The pods read it when they start: after a later
change, `kubectl -n argus-connect rollout restart deployment/argus-connect-api`.

Keep a copy of `token-pepper` where you keep passwords. No message depends on it, but without it the services' tokens stop
working and are made again.

## 4. Two things to look at in the cluster

The chart closes the namespace and lets in only the ingress controller. Its pods must carry the label the values name, and
must not be on the nodes' own network:

```sh
kubectl -n kube-system get pods -l app.kubernetes.io/name=rke2-ingress-nginx \
  -o custom-columns=POD:.metadata.name,HOSTNETWORK:.spec.hostNetwork
```

It should list the controller with `<none>` or `false`. With `true`, a policy cannot recognise it by its label: in
`networkPolicy.ingressFrom` put addresses instead, one `- ipBlock: {cidr: …}` for the nodes' network and one for the pods'. Every
pod can then reach the API, which still answers only to valid tokens. An empty list means
another label: `kubectl -n kube-system get pods --show-labels | grep nginx`.

And the name must lead to the shared nginx (`192.168.108.10`): `dig +short argus-connect.k8sda.lnf.infn.it`.

## 5. Installing

In epik8s-platform:

```sh
kubectl apply -f argocd/argus-connect.yaml
kubectl -n argus-connect get pods -w
```

Within a minute or two there are `argus-connect-postgres-0` and two `argus-connect-api-…`, all `Running` and ready. Without
Argo CD: `helm install argus-connect charts/argus-connect -n argus-connect -f charts/argus-connect/values-k8sda.yaml`.

Then check, from a computer on the network of the control room:

```sh
curl -s https://argus-connect.k8sda.lnf.infn.it/ready       # {"status":"ready"}
curl -s https://argus-connect.k8sda.lnf.infn.it/v1/meta     # its version and beamlines
kubectl -n argus-connect exec deploy/argus-connect-api -c api -- sh -c 'touch /data/attachments/t && rm /data/attachments/t && echo writable'
```

| What you see | Why |
|---|---|
| `migrate` says "waiting for the database" for up to two minutes | Normal at the first start |
| `migrate` ends with "password authentication failed" | The volume holds a database made with another password: the Secret was made again |
| `ImagePullBackOff` | The image is private (step 1), or `image.*` is wrong |
| 503 from nginx, pods ready | The controller is not let in: step 4 |
| "ARGUS Connect cannot reach the sign-in service" | Keycloak is not reached: `networkPolicy.egress` and `providers[].jwks_uri` |
| "This sign-in is for another application" | `providers[].audience` is not the one in the token |
| `/data/attachments`: permission denied | The storage does not apply `fsGroup`: give the volume's directory to group 10001 |

## 6. Turning it on in BTF's dashboard

In `epik8s-btf`, `deploy/values.yaml`, two changes:

```yaml
epicsConfiguration:
  services:
    argusConnect:                 # new: where Connect is. It deploys nothing.
      enabled: true
      url: https://argus-connect.k8sda.lnf.infn.it
    dashboard:
      gitRepoConfig:
        branch: feat/argus-connect      # was main, until that branch is merged
```

The dashboard is built when its pod starts, so sync BTF's application in Argo CD; if its pod is not replaced by that, restart it.
The old pod answers until the new one is ready (about a minute), and stays if the build fails. People see Connect when they reload
the page: tell the control room first. The application stays `OutOfSync` afterwards, as it was before: its chart asks for an NFS
option (`nolock`) in a place where Kubernetes drops it.

People sign in as always. The chat button in the top bar opens Connect in place of the old chat. The history of the old chat is not
moved; it is still there if you go back.

Merging the dashboard's branch into `main` brings the code to every beamline at its dashboard's next start, but shows nothing
where the configuration has no `argusConnect`.

**Going back:** remove the two changes, sync, restart the pod. The old chat is there again, and Connect keeps its messages.

## 7. The backup

In epik8s-platform, `values-k8sda.yaml`, under `clusterBackup.centralServices`:

```yaml
    argusConnect:
      enabled: true
```

Not before step 5: a backup of something that is not there makes the whole nightly job fail. The core
domain is not synced automatically: in Argo CD, sync only the CronJob `cluster-backup` of `epik8s-platform-core`. Then try it now
rather than tomorrow:

```sh
kubectl -n backup create job --from=cronjob/cluster-backup connect-first-backup
kubectl -n backup logs -f job/connect-first-backup | grep -A3 "ARGUS Connect"
deploy/restore.sh              # in this repository: lists the backups with Connect in them, changes nothing
```

This runs the whole nightly backup, not only Connect's part.

## Later: INFN AAI and the Knowledge Hub

ARGUS Field signs in with INFN AAI, whose tokens carry no roles: the rights come from the Knowledge Hub's workspaces. When Field
gets its section, `values-k8sda.yaml` gets a second provider (`kind: hub`, described in `values.yaml`), the proxy in `api.env`
(`HTTPS_PROXY`, and `NO_PROXY` with `.lnf.infn.it` and `.svc.cluster.local`), and two more rules in `networkPolicy.egress`, for
the proxy and for the hub. This is not tested on a cluster yet.

## Removing it

Take it out of the dashboards first (step 6) and turn off its backup (step 7). Then
`kubectl -n argocd delete application argus-connect` and delete what is in the namespace. The two volume claims are kept on
purpose; deleting them, or the namespace, deletes the conversations.
