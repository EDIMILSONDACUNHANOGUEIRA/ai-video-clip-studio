FROM nginx:alpine@sha256:df221db836e1754089190208cee7eeda94f233197056426eda74a43ab1abeac2
COPY infra/docker/gateway.conf /etc/nginx/nginx.conf
USER 10001:10001
EXPOSE 8080 8081
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
