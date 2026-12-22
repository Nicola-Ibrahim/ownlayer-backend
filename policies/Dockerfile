FROM openpolicyagent/opa:1.0.1-static
COPY --chown=10001:10001 *.rego /policies/
USER 10001:10001
EXPOSE 8181
CMD ["run", "--server", "--addr=0.0.0.0:8181", "/policies"]
