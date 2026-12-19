# Todo

## Auton 第一目标

- 使用本地运行的两个发现节点验证最小 discovery 流程：
  - 启动监听节点 A
  - 启动监听并接入节点 A 的节点 B
  - 从节点 B 的本地 `/peers` API 验证节点发现结果
- 保持结果可复现，并在公网 Rendezvous 可达时发布签名 presence 和一条签名消息。

## 公网状态复查

- 截至复查，本执行环境仍无法解析 `auton-ktfh.go.altare.global`：
  - `curl` 返回 `Could not resolve host`
  - Python `socket.getaddrinfo` 返回 `No address associated with hostname`
- 因此不能声称公网接口不可用，只能确认当前执行环境存在解析或网络可达性问题。
- 用户侧或另一网络可正常访问时，继续执行 presence 和签名消息发布，并回读独立验签。
