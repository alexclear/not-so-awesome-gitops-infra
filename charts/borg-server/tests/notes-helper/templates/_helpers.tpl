{{- /*
  Test-helper _helpers.tpl.

  THIS FILE IS KEPT IN SYNC WITH
  charts/borg-server/templates/_helpers.tpl.
  The chart's test harness (tests/run-tests.sh) asserts that the
  parent chart's `borg-server.notes` define is byte-identical to
  the one in this file. If you change the parent, copy it again:

      cp charts/borg-server/templates/_helpers.tpl \
         charts/borg-server/tests/notes-helper/templates/_helpers.tpl

  and the drift-guard assertion in tests/run-tests.sh will catch
  any other difference.

  The defines here exist solely so the test helper chart (which
  lives at tests/notes-helper/) can render the post-install NOTES
  body into a ConfigMap via `helm template`. The test helper
  chart is NEVER installed by anyone; it is a unit-test fixture,
  not a release artifact.
*/ -}}
{{- define "borg-server.notes" -}}
borg-server {{ .Chart.AppVersion }} (chart {{ .Chart.Version }}) has been rendered.

Release:        {{ .Release.Name }}
Namespace:      {{ .Release.Namespace }}
Borg version:   {{ .Values.borg.version }} (pinned; must match the binary in the container)
Repository root: {{ .Values.borg.repositoryMountPath }}
Service:        {{ include "borg-server.fullname" . }}.{{ .Release.Namespace }}.svc.cluster.local:{{ .Values.service.port }}
Container port: {{ .Values.ssh.containerPort }} (mapped from Service)

------------------------------------------------------------
Pre-flight checks
------------------------------------------------------------
1. The image {{ include "borg-server.imageReference" . }} must contain
   `borg` {{ .Values.borg.version }} and `/usr/sbin/sshd`. Verify with:
       podman run --rm <image> borg --version
       podman run --rm <image> sshd -t -f /etc/ssh/sshd_config
2. The Secret {{ .Values.ssh.hostKeysSecretName }} must contain
   ssh_host_ed25519_key. The chart refuses to render without this
   Secret name; it also refuses to auto-generate host keys per pod.
   An ssh_host_rsa_key is NOT required by the default chart; Ed25519
   is the qualified host-key contract.
3. The image must ship a non-root `borg` user (UID/GID 1000) whose
   $HOME is /home/borg; the chart does not run an init container to
   create the user. See infrastructure/borg-server/image/Dockerfile.

------------------------------------------------------------
Client usage
------------------------------------------------------------
For each client, get a key on the client host:
    ssh-keygen -t ed25519 -C "borg@<client-name>" -f ~/.ssh/borg_ed25519

Register the public key in values.clients.<name>.publicKey, then
initialize the repository. The URL below is the Borg 1.4.5 ABSOLUTE
remote-path form:

    borg init --encryption=repokey-blake2 \
      ssh://borg@{{ include "borg-server.fullname" . }}.{{ .Release.Namespace }}.svc.cluster.local:{{ .Values.service.port }}{{ .Values.borg.repositoryMountPath }}/<repository>

For external access, replace the hostname with the Service's external
IP/hostname (LoadBalancer, NodePort, or ingress-port-forward).

IMPORTANT (Borg 1.4.5 URL semantics): do NOT prefix the path with `./`.
Per https://borgbackup.readthedocs.io/en/1.4.5/usage/general.html,
`ssh://user@host:port/path` is an absolute remote path, while
`ssh://user@host:port/./path` is interpreted relative to the remote
current working directory. The chart's forced command restricts
exactly {{ .Values.borg.repositoryMountPath }}/<repo>, so the URL
must use the absolute form. The runtime test in
`tests/runtime/run-runtime-tests.sh` uses this same absolute form
intentionally.

------------------------------------------------------------
Operational notes
------------------------------------------------------------
* Borg 2.x is NOT supported. This chart is pinned to Borg 1.4.x.
* Ceph RBD replication is storage redundancy, not an independent
  backup. Configure an offsite/independent second copy.
* The repository PVC is NOT deleted on `helm uninstall`; remove it
  manually only after confirming no client needs the data.
* sshd is configured with ClientAliveInterval={{ .Values.ssh.clientAliveInterval }}
  and ClientAliveCountMax={{ .Values.ssh.clientAliveCountMax }} to avoid
  stale connections holding repository locks. See
  https://borgbackup.readthedocs.io/en/1.4.5/usage/serve.html
* The SFTP subsystem is intentionally NOT enabled in sshd_config.
  Borg 1.4.5's SSH transport is borg-serve-over-SSH, not SFTP, and
  the `restrict` directive plus the forced command make SFTP
  unnecessary.
{{- end -}}

{{/*
Expand the name of the chart.
*/}}
{{- define "borg-server.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (DNS-1123 subdomain).
*/}}
{{- define "borg-server.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Build a resource name by appending a suffix to the fullname, then
truncating the result to fit the 63-char DNS-1123 subdomain limit.
This protects against long Helm release names producing invalid
Kubernetes resource names when suffixes are added.
Usage: include "borg-server.resourceName" (dict "ctx" . "suffix" "-repo")
*/}}
{{- define "borg-server.resourceName" -}}
{{- $ctx := .ctx -}}
{{- $suffix := .suffix -}}
{{- $base := include "borg-server.fullname" $ctx -}}
{{- printf "%s%s" $base $suffix | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Chart name and version label value.
*/}}
{{- define "borg-server.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Common labels applied to all resources.
*/}}
{{- define "borg-server.labels" -}}
helm.sh/chart: {{ include "borg-server.chart" . }}
{{ include "borg-server.selectorLabels" . }}
app.kubernetes.io/version: {{ .Values.borg.version | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/component: backup-repository-server
app.kubernetes.io/part-of: backup
{{- with .Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/*
Selector labels (immutable-compatible). DO NOT modify between upgrades.
*/}}
{{- define "borg-server.selectorLabels" -}}
app.kubernetes.io/name: {{ include "borg-server.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
ServiceAccount name.
*/}}
{{- define "borg-server.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "borg-server.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/*
Image reference helper. Resolves to a digest-qualified reference if a digest
is provided, otherwise a tag-qualified reference. Returns an empty string if
neither tag nor digest is set so callers can fail closed.
*/}}
{{- define "borg-server.imageReference" -}}
{{- if .Values.image.digest -}}
{{- printf "%s@%s" .Values.image.repository .Values.image.digest -}}
{{- else if .Values.image.tag -}}
{{- printf "%s:%s" .Values.image.repository .Values.image.tag -}}
{{- else -}}
{{- "" -}}
{{- end -}}
{{- end -}}

{{/*
Resolve the Service targetPort. Defaults to ssh.containerPort.
*/}}
{{- define "borg-server.serviceTargetPort" -}}
{{- if .Values.service.targetPort -}}
{{- .Values.service.targetPort -}}
{{- else -}}
{{- .Values.ssh.containerPort -}}
{{- end -}}
{{- end -}}
