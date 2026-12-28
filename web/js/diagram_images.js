import { post } from './core.js';

const limit = 256 * 1024;
export const imageSize = nodes => nodes.reduce((total,n)=>total+(n.image?.length||0),0);

export function checkSize(nodes) {
  if (imageSize(nodes)>limit) throw new Error('В схеме допускается до 256 КиБ изображений с учётом кодирования.');
}

// Преобразование в PNG убирает метаданные исходного файла.
// SVG не передаётся браузеру для отрисовки до проверки на сервере.
async function prepare(file) {
  if (/\.svg$/i.test(file.name)) {
    if (file.size>65536) throw new Error('Размер SVG превышает 64 КиБ.');
    const bytes=new Uint8Array(await file.arrayBuffer());
    let data='';
    for (let i=0;i<bytes.length;i+=4096) data+=String.fromCharCode(...bytes.subarray(i,i+4096));
    return 'data:image/svg+xml;base64,'+btoa(data);
  }
  if (file.size>4194304) throw new Error('Выберите PNG или JPEG размером до 4 МиБ.');
  const header = new Uint8Array(await file.slice(0,8).arrayBuffer());
  if (!(header[0]===137 && header[1]===80 && header[2]===78 && header[3]===71) &&
      !(header[0]===255 && header[1]===216 && header[2]===255))
    throw new Error('Выберите PNG, JPEG или SVG.');
  const bitmap=await createImageBitmap(file);
  try {
    const canvas=document.createElement('canvas');
    for (const width of [360,270,180]) {
      const ratio=Math.min(1,width/bitmap.width,width/2/bitmap.height);
      canvas.width=Math.max(1,Math.round(bitmap.width*ratio));
      canvas.height=Math.max(1,Math.round(bitmap.height*ratio));
      canvas.getContext('2d').drawImage(bitmap,0,0,canvas.width,canvas.height);
      const data=canvas.toDataURL('image/png');
      if (data.length<=87000) return data;
    }
    throw new Error('Уменьшите размер рисунка.');
  } finally { bitmap.close(); }
}

export async function importImage(file) {
  const image=await prepare(file);
  const result=await post('/v2/diagrams/images',{image});
  return result.image;
}
