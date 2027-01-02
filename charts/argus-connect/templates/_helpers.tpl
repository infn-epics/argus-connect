{{- define "connect.labels" -}}
app.kubernetes.io/name: argus-connect
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{- define "connect.image" -}}
{{ required "image.repository is required: where the image was pushed (docs/installation.md)" .Values.image.repository }}:{{ required "image.tag is required" .Values.image.tag }}
{{- end }}

{{/* What the API, its migration and the daily clean-up are told. */}}
{{- define "connect.env" -}}
- name: DATABASE_URL
  valueFrom: {secretKeyRef: {name: {{ .Values.existingSecret }}, key: database-url}}
- name: CONNECT_TOKEN_PEPPER
  valueFrom: {secretKeyRef: {name: {{ .Values.existingSecret }}, key: token-pepper}}
- {name: CONNECT_OIDC_PROVIDERS, value: {{ toJson .Values.providers | quote }}}
- {name: CONNECT_SCOPES, value: {{ join "," .Values.scopes | quote }}}
- {name: CONNECT_FACILITY_NAME, value: {{ .Values.facilityName | quote }}}
- {name: CONNECT_CORS_ORIGINS, value: {{ join "," .Values.corsOrigins | quote }}}
- {name: CONNECT_ATTACHMENTS_DIR, value: /data/attachments}
- {name: CONNECT_ATTACHMENT_MAX_BYTES, value: {{ mul .Values.attachments.maxMegabytes 1048576 | quote }}}
- {name: CONNECT_RETENTION_DAYS, value: {{ .Values.retentionDays | quote }}}
- {name: CONNECT_AUDIT_DAYS, value: {{ .Values.auditDays | quote }}}
- {name: CONNECT_WRITES_PER_MINUTE, value: {{ .Values.writesPerMinute | quote }}}
{{- with .Values.argus }}
- {name: CONNECT_ARGUS, value: {{ toJson . | quote }}}
- name: CONNECT_ARGUS_KEY
  # Without it the chat works all the same, and ARGUS says that its model is not available.
  valueFrom: {secretKeyRef: {name: {{ $.Values.existingSecret }}, key: argus-key, optional: true}}
{{- end }}
{{- range $k, $v := .Values.api.env }}
- {name: {{ $k }}, value: {{ $v | quote }}}
{{- end }}
{{- end }}

{{/* Kept when the release or the Argo CD application goes, or stops naming it: its loss is the loss of the data. */}}
{{- define "connect.keep" -}}
helm.sh/resource-policy: keep
argocd.argoproj.io/sync-options: Prune=false,Delete=false
{{- end }}

{{/* No Kubernetes token, not root, no capabilities, nothing written but the volumes: Pod Security "restricted". */}}
{{- define "connect.podSecurity" -}}
automountServiceAccountToken: false
securityContext:
  runAsNonRoot: true
  runAsUser: {{ . }}
  runAsGroup: {{ . }}
  fsGroup: {{ . }}
  fsGroupChangePolicy: OnRootMismatch
  seccompProfile: {type: RuntimeDefault}
{{- end }}
{{- define "connect.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: {drop: [ALL]}
{{- end }}
{{- define "connect.pullSecrets" -}}
{{- with .Values.image.pullSecrets }}
imagePullSecrets:
  {{- range . }}
  - name: {{ . }}
  {{- end }}
{{- end }}
{{- end }}
