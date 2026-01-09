import streamlit as st
import time
import asyncio
import edge_tts
import sqlite3
import requests
import json
import datetime
import random
from openai import OpenAI
from aip import AipOcr, AipSpeech 
from streamlit_mic_recorder import mic_recorder 

# ================= 🔴 全局配置区域 =================

# 1. DeepSeek 配置
DEEPSEEK_API_KEY = "sk-9b372571ec6d42c98b6433cee6a486c8"
DEEPSEEK_BASE_URL = "https://api.deepseek.com"

# 2. 百度 AI 配置 (OCR + 语音)
BAIDU_APP_ID = ""       
BAIDU_API_KEY = ""      
BAIDU_SECRET_KEY = ""   

# 3. 高德地图配置
# 🔴 如果填了这里，就搜真实医院；如果不填，系统会自动用模拟数据演示！
AMAP_KEY = ""  

# ================= 💾 数据库服务 =================

def init_db():
    conn = sqlite3.connect('medicine_box.db')
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS history
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  date TEXT,
                  med_name TEXT,
                  notes TEXT)''')
    conn.commit()
    conn.close()

def save_history(med_name, notes):
    conn = sqlite3.connect('medicine_box.db')
    c = conn.cursor()
    date_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    c.execute("INSERT INTO history (date, med_name, notes) VALUES (?, ?, ?)", 
              (date_str, med_name, notes))
    conn.commit()
    conn.close()

def get_history():
    conn = sqlite3.connect('medicine_box.db')
    c = conn.cursor()
    c.execute("SELECT date, med_name FROM history ORDER BY id DESC LIMIT 5")
    rows = c.fetchall()
    conn.close()
    return rows

init_db()

# ================= 🗺️ 地图服务 (混合模式) =================

def get_nearby_hospitals_mock(city_name):
    """【备用方案】如果没有地图Key，生成模拟数据"""
    if not city_name: city_name = "本市"
    hospitals = [
        {"name": f"{city_name}第一人民医院", "type": "三甲综合", "dist": 3.5, "address": "中山路88号", "features": "权威、设备全"},
        {"name": f"{city_name}中心医院", "type": "三甲综合", "dist": 5.2, "address": "解放路1号", "features": "心血管强"},
        {"name": "幸福街道社区卫生中心", "type": "社区医院", "dist": 0.8, "address": "幸福路200号", "features": "近、不排队"},
        {"name": "阳光全科诊所", "type": "诊所", "dist": 0.3, "address": "小区南门旁", "features": "处理小病"}
    ]
    hospitals.sort(key=lambda x: x['dist'])
    return hospitals

def get_real_hospitals(keyword, city="北京市"):
    """尝试调用真实地图API"""
    if not AMAP_KEY:
        return [] # 没填Key

    try:
        geo_url = f"https://restapi.amap.com/v3/geocode/geo?address={keyword}&city={city}&output=json&key={AMAP_KEY}"
        geo_res = requests.get(geo_url).json()
        
        if geo_res['status'] == '1' and len(geo_res['geocodes']) > 0:
            location = geo_res['geocodes'][0]['location']
            # 搜索周边医疗设施
            search_url = f"https://restapi.amap.com/v3/place/around?key={AMAP_KEY}&location={location}&types=090000&radius=5000&sortrule=distance&output=json"
            search_res = requests.get(search_url).json()
            
            if search_res['status'] == '1':
                hospitals = []
                for pois in search_res['pois'][:6]: 
                    # 简单判断类型 (根据typecode或名称)
                    h_type = "综合医院"
                    if "社区" in pois['name'] or "卫生" in pois['name']: h_type = "社区医院"
                    elif "三级甲等" in str(pois.get('biz_ext', {})): h_type = "三甲医院"
                    
                    hospitals.append({
                        "name": pois['name'],
                        "type": h_type,
                        "dist": int(pois['distance']) / 1000,
                        "address": pois['address'],
                        "features": pois['type'] # 真实API返回的类型描述
                    })
                return hospitals
    except Exception as e:
        print(f"地图API出错: {e}")
        return []
    return []

# ================= 🧠 AI 与 语音服务 =================

def baidu_speech_to_text(audio_bytes):
    if not BAIDU_APP_ID: return "请配置百度Key"
    try:
        client = AipSpeech(BAIDU_APP_ID, BAIDU_API_KEY, BAIDU_SECRET_KEY)
        result = client.asr(audio_bytes, 'wav', 16000, {'dev_pid': 1537})
        if result['err_no'] == 0: return result['result'][0]
        else: return f"识别不清: {result['err_msg']}"
    except Exception as e: return f"语音错: {e}"

def get_ocr_result(file_bytes):
    if BAIDU_APP_ID and BAIDU_API_KEY:
        try:
            client = AipOcr(BAIDU_APP_ID, BAIDU_API_KEY, BAIDU_SECRET_KEY)
            result = client.basicGeneral(file_bytes)
            if 'words_result' in result:
                text_list = [item['words'] for item in result['words_result']]
                return "\n".join(text_list), "✅ 百度OCR"
        except: pass
    return "【模拟数据】阿莫西林...（未配置Key）", "⚠️ 模拟模式"

def get_ai_advice(text_content, current_meds, hospitals_list, persona):
    if not DEEPSEEK_API_KEY: return "请配置 DeepSeek Key", "Error"

    try:
        client = OpenAI(api_key=DEEPSEEK_API_KEY, base_url=DEEPSEEK_BASE_URL)
        
        # 🎭 人设切换
        if persona == "儿女模式":
            role_desc = "你是老人的孩子（小天），语气孝顺、亲切。叫‘爸/妈’。"
        else:
            role_desc = "你是专业的全科医生，语气温和、负责。叫‘您’。"

        # 构建医院列表字符串
        hospitals_str = "暂无周边数据"
        if hospitals_list:
            hospitals_str = "\n".join([f"- {h['name']} ({h['type']}) 距离{h['dist']}km" for h in hospitals_list])

        system_prompt = f"""
        {role_desc}
        你的任务是读药盒并推荐医院。
        
        【重要逻辑】
        1. 必须根据病情严重程度，从我提供的【周边医院列表】中明确推荐一家。
        2. 小病推荐最近的社区医院，大病推荐三甲。
        3. 语气要口语化，不要列 1.2.3.。
        """
        
        user_prompt = f"""
        【药盒】：{text_content}
        【在吃药】：{current_meds}
        【周边医院列表】：
        {hospitals_str}
        
        请回复：
        1. 药的讲解。
        2. 明确建议去列表里的哪家医院？为什么？
        3. 最后一行只写：[药名:XXX]
        """

        response = client.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            temperature=0.7
        )
        content = response.choices[0].message.content
        
        med_name = "未知药物"
        if "[药名:" in content:
            try:
                med_name = content.split("[药名:")[1].split("]")[0]
                content = content.replace(f"[药名:{med_name}]", "")
            except: pass
                
        return content, med_name
    except Exception as e:
        return f"AI 思考失败: {e}", "Error"

async def text_to_speech_edge(text, output_file="advice.mp3", persona="医生模式"):
    voice = "zh-CN-YunxiNeural"
    if persona == "儿女模式": voice = "zh-CN-XiaoxiaoNeural"
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(output_file)
    return output_file

# ================= 🎨 页面 UI =================

st.set_page_config(page_title="智能药盒 - 关爱版", page_icon="❤️", layout="wide")

st.markdown("""
<style>
    .stApp { font-family: "Microsoft YaHei"; }
    .hospital-card { background: #f0f2f6; padding: 10px; border-radius: 8px; margin-bottom: 8px; border-left: 5px solid #4CAF50; }
    .hospital-tag { font-size: 12px; background: #e1e1e1; padding: 2px 5px; border-radius: 4px; color: #555; }
    .history-card { background: #e3f2fd; padding: 10px; border-radius: 8px; margin-bottom: 5px; border-left: 4px solid #2196F3; }
</style>
""", unsafe_allow_html=True)

# --- 侧边栏 ---
with st.sidebar:
    st.markdown("### ⚙️ 模式设置")
    persona = st.radio("AI 身份", ["医生模式", "儿女模式"])
    
    st.markdown("---")
    st.markdown("### 📍 您的位置")
    
    # 语音输入位置
    col_l1, col_l2 = st.columns([1,4])
    with col_l1:
        audio_loc = mic_recorder(start_prompt="🎤", stop_prompt="⏹️", key='loc_rec')
    with col_l2:
        loc_text = st.session_state.get('loc_txt', "上海市人民广场")
        if audio_loc:
            t = baidu_speech_to_text(audio_loc['bytes'])
            if t: loc_text = t
            st.session_state['loc_txt'] = loc_text
        final_loc = st.text_input("位置", value=loc_text, label_visibility="collapsed")
    
    st.markdown("### 🏥 周边医疗")
    
    # 🔥 核心修复：智能数据源切换
    # 1. 尝试获取真实数据
    hospitals = get_real_hospitals(final_loc)
    data_source = "真实地图数据"
    
    # 2. 如果没配置Key或搜不到，回退到模拟数据
    if not hospitals:
        hospitals = get_nearby_hospitals_mock(final_loc)
        data_source = "模拟演示数据 (未配置地图Key)"
    
    st.caption(f"数据来源: {data_source}")
    
    # 🔥 核心修复：恢复 UI 渲染循环
    for h in hospitals:
        st.markdown(f"""
        <div class="hospital-card">
            <div style="display:flex; justify-content:space-between;">
                <b>{h['name']}</b>
                <span style="color:#e67e22; font-weight:bold;">{h['dist']}km</span>
            </div>
            <div style="margin-top:4px;">
                <span class="hospital-tag">{h['type']}</span>
            </div>
            <div style="font-size:12px; color:#666; margin-top:4px;">{h.get('features','')}</div>
        </div>
        """, unsafe_allow_html=True)

# --- 主界面 ---
st.title("❤️ 智能家庭药箱")

# 药箱记忆
with st.expander("📅 家庭药箱记录", expanded=False):
    rows = get_history()
    if rows:
        for d, n in rows: st.markdown(f"<div class='history-card'><b>{d}</b> 存入: {n}</div>", unsafe_allow_html=True)
    else: st.caption("暂无记录")

# 正在吃的药
with st.container(border=True):
    st.markdown("### 💊 正在服用的药")
    c1, c2 = st.columns([1, 5])
    with c1:
        audio_med = mic_recorder(start_prompt="🎤 说药名", stop_prompt="⏹️", key='med_rec')
    with c2:
        m_txt = st.session_state.get('med_txt', "")
        if audio_med:
            t = baidu_speech_to_text(audio_med['bytes'])
            if t: m_txt = t
        curr_meds = st.text_input("药名", value=m_txt, placeholder="无", label_visibility="collapsed")

# 拍照
with st.container(border=True):
    t1, t2 = st.tabs(["📸 拍照", "🖼️ 上传"])
    target = None
    with t1: 
        c = st.camera_input("cam", label_visibility="collapsed")
        if c: target = c
    with t2: 
        u = st.file_uploader("up", type=['jpg','png'], label_visibility="collapsed")
        if u: target = u

if target and st.button("开始分析", type="primary"):
    status = st.status("处理中...", expanded=True)
    
    status.write("👀 识别中...")
    ocr_txt, _ = get_ocr_result(target.getvalue())
    
    status.write("🧠 AI正在分析病情与医院...")
    # 把刚才准备好的 hospitals 列表传给 AI
    ai_reply, med_name = get_ai_advice(ocr_txt, curr_meds, hospitals, persona)
    
    if med_name != "未知药物": save_history(med_name, "已分析")
    
    status.write("🎙️ 合成语音...")
    asyncio.run(text_to_speech_edge(ai_reply, "res.mp3", persona))
    
    status.update(label="完成", state="complete")
    
    st.divider()
    st.audio("res.mp3", format="audio/mp3", start_time=0)
    st.success(f"AI 建议：\n\n{ai_reply}")