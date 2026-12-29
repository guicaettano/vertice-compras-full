export async function POST(request) {
  const host=request.headers.get("host");
  const type=request.headers.get("content-type") || "";
  if (!/^(127\.0\.0\.1|localhost):\d+$/.test(host) ||
      request.headers.get("origin") !== "http://"+host ||
      !type.startsWith("multipart/form-data;")) {
    return Response.json({detail:"Use a página local de compras."},{status:403});
  }
  const length = request.headers.get("content-length");
  if (!length || !/^\d+$/.test(length) || !request.body) {
    return Response.json({detail:"Informe o tamanho do envio."},{status:411});
  }
  if (Number(length) > 41*1024*1024) {
    return Response.json({detail:"Envie até 40 MB de arquivos."},{status:413});
  }
  try {
    const reader = request.body.getReader();
    const chunks = [];
    let size = 0;
    while (true) {
      const {done,value} = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > Number(length)) {
        await reader.cancel();
        return Response.json({detail:"Tamanho do envio excedido."},{status:413});
      }
      chunks.push(value);
    }
    if (size !== Number(length)) return Response.json({detail:"Envio incompleto."},{status:400});
    const response=await fetch("http://127.0.0.1:8000/api/estoque/reposicao",{
      method:"POST",headers:{"content-type":type},body:new Blob(chunks),cache:"no-store"
    });
    return Response.json(await response.json(),{status:response.status});
  } catch {
    return Response.json({detail:"Serviço de compras indisponível. Verifique a API local."},{status:502});
  }
}
