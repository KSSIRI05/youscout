{{- define "youscout.image" -}}
{{ .root.Values.image.registry }}/{{ .name }}:{{ .tag | default (required "image.tag est obligatoire" .root.Values.image.tag) }}
{{- end }}
{{- define "youscout.labels" -}}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/part-of: youscout
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
{{- end }}
{{- define "youscout.secretEnv" -}}
- name: {{ .name }}
  valueFrom: {secretKeyRef: {name: {{ .root.Values.secretName }}, key: {{ .key }}}}
{{- end }}
