FROM openpolicyagent/opa:1.0.1-static@sha256:46e10721113652fee1f553960cc5a0d96a01164760efc5e9423bbc1cc453b31d
COPY --chown=10001:10001 decision.rego /policies/
COPY --chown=10001:10001 common/*.rego /policies/common/
COPY --chown=10001:10001 identity/*.rego /policies/identity/
COPY --chown=10001:10001 hub/*.rego /policies/hub/
USER 10001:10001
EXPOSE 8181
CMD ["run", "--server", "--addr=0.0.0.0:8181", "/policies"]
