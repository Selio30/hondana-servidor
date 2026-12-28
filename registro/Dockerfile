FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 REGISTRO_DATOS=/datos REGISTRO_CLAVE=/datos/clave REGISTRO_PUERTO=8092
WORKDIR /app
COPY registro.py ./
RUN mkdir -p /datos && chown 1000:1000 /datos
USER 1000:1000
EXPOSE 8092
# La primera vez crea la clave con la que entran la app y el navegador.
CMD ["sh", "-c", "test -f \"$REGISTRO_CLAVE\" || python3 -I registro.py --crear-clave \"$REGISTRO_CLAVE\"; exec python3 -I registro.py"]
