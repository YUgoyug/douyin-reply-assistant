import json
from pathlib import Path

root=Path(__file__).resolve().parents[1]
out=root/'private-output'
out.mkdir(exist_ok=True)
url=json.loads((root/'state/phone-public.json').read_text(encoding='utf-8'))['url']
password=(root/'state/phone-control-password.txt').read_text(encoding='utf-8').strip()
text=f'''手机控制入口

网址：{url}
访问密码：{password}

使用方法：
1. 手机浏览器打开上面的网址（可以用手机流量）
2. 输入访问密码，进入控制台
3. 可以开启、暂停自动回复，切换图片识别，修改补充回复要求

访问密码不是抖音或ChatGPT密码，不要把它和网址一起转给别人
电脑必须保持开机和联网，关闭电脑后无法远程控制
这个试用入口的免费网址可能随时变化，重启连接后也可能变化；本文件和二维码会更新为最新网址
如果手机上的旧网址失效，需要回电脑查看本文件中的最新网址；不适合依赖固定网址长期无人值守
“停止手机控制”只关闭远程入口，不会关闭自动回复；要停自动回复，请使用控制台的暂停按钮或“停止自动回复”
此方案不保证一直可用，固定网址需要后续配置
临时通道说明：https://localhost.run/docs/faq
'''
(out/'手机控制入口.txt').write_text(text,encoding='utf-8-sig')
try:
    import qrcode
    qrcode.make(url).save(out/'手机控制二维码.png')
except ImportError:
    pass
print('Phone access instructions exported')
