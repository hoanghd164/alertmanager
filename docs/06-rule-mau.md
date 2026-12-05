# 06 · Thư viện rule mẫu

Mọi block dưới đây được `tests/test_docs_examples.py` nạp **cùng nhau** thành một project: load + lint không lỗi,
không cảnh báo, `id` không trùng.

Điều test **không** kiểm: tên metric có tồn tại trong exporter của bạn hay không. PromQL ở đây là mẫu viết theo
tên metric phổ biến (node_exporter, ceph-mgr prometheus module, blackbox_exporter, kube-state-metrics,
haproxy_exporter); **chưa kiểm chứng với cluster thật**. Chạy query trên Prometheus trước khi bật rule.

Trước khi dùng:

- Đổi tên `notify` cho khớp `notify.yml` của bạn (ví dụ dưới dùng `ceph-team`, `k8s-team`, `web-team`, `escalate`).
- Các rule giả định series có label `hostname` (thêm bằng relabel nếu exporter chỉ có `instance`). `instance` và
  `job` bị bỏ khỏi định danh theo mặc định ([04](04-cau-hinh.md)).
- `groups:` giới hạn rule vào đúng nhóm cluster (regex khớp toàn phần tên group).

## 1. HTTP

```yaml
# example: rule
rules:
  - id: http-status
    title: HTTP status
    query: probe_http_status_code
    states: http
    bad: [5xx, 404]
    for: 1m
    notify: web-team
    groups: 'WEB-.*'
    message: "{{ labels.target }} answered {{ state }}"

  - id: http-latency
    title: HTTP latency
    query: probe_duration_seconds * 1000
    levels: {800: warning, 2000: critical}
    unit: ms
    hysteresis: 100
    for: 3m
    notify: web-team
    groups: 'WEB-.*'
    message: "{{ labels.target }} took {{ value }}{{ unit }}"

  - id: tls-cert-expiry
    title: TLS certificate expires soon
    query: (probe_ssl_earliest_cert_expiry - time()) / 86400
    when: '<'
    levels: {14: warning, 3: critical}
    unit: days
    for: 0
    every: 1h
    repeat: 1d
    notify: web-team
    groups: 'WEB-.*'
    message: "{{ labels.target }} expires in {{ value }} {{ unit }}"
```

`tls-cert-expiry` dùng `when: '<'`: ngưỡng thấp hơn nặng hơn. `for: 0` + `every: 1h`: kiểm mỗi giờ, báo ngay.

## 2. Disk, CPU, memory

```yaml
# example: rule
rules:
  - id: disk-used
    title: Disk used
    query: 100 * (1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay"} / node_filesystem_size_bytes{fstype!~"tmpfs|overlay"})
    levels: {80: warning, 90: critical}
    unit: '%'
    hysteresis: 2
    for: 5m
    repeat: 12h
    notify: {default: team, critical: escalate}
    drop_labels: [job, instance, prometheus, prometheus_replica, __replica__, device, fstype]
    message: "{{ labels.hostname }} {{ labels.mountpoint }} is {{ value }}{{ unit }} full"

  - id: disk-free-gb
    title: Disk free space
    query: node_filesystem_avail_bytes{mountpoint="/var/lib/ceph"} / 1e9
    when: '<'
    levels: {100: warning, 20: critical}
    unit: GB
    for: 5m
    notify: ceph-team
    message: "{{ labels.hostname }} has {{ value }}{{ unit }} free"

  - id: cpu-used
    title: CPU used
    query: 100 - avg by (hostname) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100
    levels: {85: warning, 95: critical}
    unit: '%'
    hysteresis: 3
    for: 10m
    notify: team
    message: "CPU {{ labels.hostname }} {{ value }}{{ unit }}"

  - id: mem-used
    title: Memory used
    query: 100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)
    levels: {90: warning, 96: critical}
    unit: '%'
    for: 10m
    notify: team

  - id: node-load
    title: Load per core
    query: node_load5 / count by (hostname) (node_cpu_seconds_total{mode="idle"})
    levels: {1.5: warning, 3: critical}
    unit: x
    for: 10m
    notify: team
```

`disk-used` bỏ thêm `device`, `fstype` khỏi định danh để một mountpoint là một series; label `mountpoint` còn lại
nên được dùng trong `message`.

## 3. Ceph

```yaml
# example: rule
rules:
  - id: ceph-health
    title: Ceph health
    query: ceph_health_status
    states: {0: OK, 1: WARN, 2: ERR}
    bad: {1: warning, 2: critical}
    for: 2m
    groups: 'CEPH-.*'
    notify: {default: ceph-team, critical: escalate}
    runbook: "https://wiki.example.com/runbooks/ceph-health"
    message: "Cluster health is {{ state }}"
    resolved_message: "Cluster health is back to OK"

  - id: ceph-osd-down
    title: OSD down
    query: ceph_osd_up
    states: {0: down, 1: up}
    bad: {0: error}
    for: 2m
    groups: 'CEPH-.*'
    notify: ceph-team
    message: "{{ labels.ceph_daemon }} is {{ state }}"

  - id: ceph-osd-nearfull
    title: OSD utilisation
    query: 100 * ceph_osd_stat_bytes_used / ceph_osd_stat_bytes
    levels: {80: warning, 85: error, 90: critical}
    unit: '%'
    hysteresis: 2
    for: 5m
    groups: 'CEPH-.*'
    notify: {default: ceph-team, critical: escalate}
    message: "{{ labels.ceph_daemon }} is {{ value }}{{ unit }} full"

  - id: ceph-pool-used
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {75: warning, 90: critical}
    unit: '%'
    hysteresis: 3
    for: 5m
    groups: 'CEPH-.*'
    notify: {default: ceph-team, critical: escalate}
    overrides:
      - match: {name: "scratch.*"}
        levels: {95: critical}
    message: "Pool {{ labels.name }} is {{ value }}{{ unit }} full"

  - id: ceph-pg-not-active
    title: PGs not active
    query: ceph_pg_total - ceph_pg_active
    levels: {1: warning, 50: critical}
    unit: PGs
    for: 5m
    groups: 'CEPH-.*'
    notify: {default: ceph-team, critical: escalate}

  - id: ceph-mon-quorum
    title: Monitor out of quorum
    query: ceph_mon_quorum_status
    states: {0: out of quorum, 1: in quorum}
    bad: {0: critical}
    for: 2m
    groups: 'CEPH-.*'
    notify: escalate
    message: "{{ labels.ceph_daemon }} is {{ state }}"

  - id: ceph-slow-ops
    title: Slow ops
    query: ceph_healthcheck_slow_ops
    levels: {1: warning, 20: critical}
    unit: ops
    for: 5m
    groups: 'CEPH-.*'
    notify: ceph-team
```

Các rule Ceph dùng `groups: 'CEPH-.*'` và nên kết hợp `datasources.canary` để chỉ hỏi replica đang có metric ceph
([09](09-nguon-du-lieu.md)). `ceph-health` là rule `states`: chuyển WARN → ERR là một tin `band_up`.

## 4. Node down (cha) và rule con

Một node chết sinh ra hàng chục alert No data của các rule khác. Khai rule cha `node-down` và cho rule con
`depends_on` + `match_on`: khi cha pending/firing cho `hostname` đó, con bị đóng băng, chỉ còn **một** tin "Node down".

```yaml
# example: rule
rules:
  - id: node-down
    title: Node down
    query: up{job="node"}
    states: {0: down, 1: up}
    bad: {0: critical}
    for: 1m
    notify: escalate
    drop_labels: [job, instance, prometheus, prometheus_replica, __replica__]
    message: "{{ labels.hostname }} is {{ state }}"

  - id: node-down-disk
    title: Disk used (guarded)
    query: 100 * (1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"})
    levels: {80: warning, 90: critical}
    unit: '%'
    for: 5m
    notify: team
    depends_on: [node-down]
    match_on: [hostname]

  - id: node-down-cpu
    title: CPU used (guarded)
    query: 100 - avg by (hostname) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100
    levels: {90: warning}
    unit: '%'
    for: 10m
    notify: team
    depends_on: [node-down]
    match_on: [hostname]
```

Lưu ý:

- `up` có sẵn cho target Prometheus scrape; không có với pushgateway, federation, recording rule. Khi đó viết rule
  cha bằng query khác. Cha là rule thường, query tuỳ ý.
- Cha và con phải có chung label `match_on` sau `drop_labels`. Nếu exporter ceph dùng label khác
  (`ceph_daemon`, `instance` cổng khác) hãy thêm `hostname` bằng relabel hoặc `label_replace`.
- Hold chỉ trong cùng datasource group. Timeline: [07 §9](07-co-che-canh-bao.md#9-inhibit-và-hold).

## 5. RGW (qua load balancer)

```yaml
# example: rule
rules:
  - id: rgw-5xx-ratio
    title: RGW 5xx ratio
    query: 100 * sum by (backend) (rate(haproxy_backend_http_responses_total{code="5xx", backend=~"rgw.*"}[5m])) / sum by (backend) (rate(haproxy_backend_http_responses_total{backend=~"rgw.*"}[5m]))
    levels: {2: warning, 10: critical}
    unit: '%'
    hysteresis: 1
    for: 5m
    groups: 'CEPH-.*'
    notify: {default: ceph-team, critical: escalate}
    message: "Backend {{ labels.backend }}: {{ value }}{{ unit }} of requests are 5xx"
```

Backend không có request nào trong 5 phút làm mẫu số = 0 → NaN → bị bỏ (series coi là vắng, rule đi theo `on_absent`).

## 6. Kubernetes

```yaml
# example: rule
rules:
  - id: k8s-node-notready
    title: Kubernetes node not ready
    query: kube_node_status_condition{condition="Ready", status="true"}
    states: {0: not ready, 1: ready}
    bad: {0: critical}
    for: 3m
    groups: 'K8S-.*'
    notify: k8s-team
    drop_labels: [job, instance, prometheus, prometheus_replica, __replica__, status, condition]
    message: "Node {{ labels.node }} is {{ state }}"

  - id: k8s-pod-restarts
    title: Pod restarting
    query: increase(kube_pod_container_status_restarts_total[15m])
    levels: {3: warning, 10: critical}
    unit: restarts/15m
    for: 0
    every: 1m
    repeat: 1h
    groups: 'K8S-.*'
    notify: k8s-team
    message: "{{ labels.namespace }}/{{ labels.pod }} restarted {{ value }} times in 15m"

  - id: k8s-pod-stuck
    title: Pod stuck Pending/Unknown
    query: sum by (namespace, pod) (kube_pod_status_phase{phase=~"Pending|Unknown"})
    levels: {1: warning}
    unit: ''
    for: 15m
    groups: 'K8S-.*'
    notify: k8s-team
    message: "{{ labels.namespace }}/{{ labels.pod }} is not running"
```
