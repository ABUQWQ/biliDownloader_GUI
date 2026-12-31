import webbrowser
from copy import deepcopy
from PySide6.QtWidgets import QWidget, QGraphicsDropShadowEffect
from PySide6.QtCore import Qt, QPoint, Signal
from UI.bilidsetting import Ui_Form
from BiliWorker.extra import checkProxy


############################################################################################
# 高级设置窗口类
class SettingWindow(QWidget, Ui_Form):
    _signal = Signal(dict)

    def __init__(self, ins_dict, parent=None):
        super(SettingWindow, self).__init__(parent)
        self.setupUi(self)
        self.Move = False
        self.ins_dict = ins_dict
        self.ts = None
        self._closing = False
        self.edit_cookies.setPlainText(ins_dict["cookie"])
        self.cb_useProxy.setChecked(ins_dict["useProxy"])
        self.lineEdit.setText(ins_dict["Proxy"]["http"])
        self.dl_err.setValue(ins_dict["dl_err"])
        self.chunk_size.setValue(ins_dict["chunk_size"])
        if self.ins_dict['ProxyAuth']['inuse']:
            self.cb_useAuth.setChecked(True)
            self.le_AuthUsr.setEnabled(True)
            self.le_AuthPwd.setEnabled(True)
        self.le_AuthUsr.setText(ins_dict['ProxyAuth']['usr'])
        self.le_AuthPwd.setText(ins_dict['ProxyAuth']['pwd'])
        # 设置父窗口阻塞与窗口透明
        self.setWindowModality(Qt.ApplicationModal)
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        # 设置鼠标动作位置
        self.m_Position = QPoint(0, 0)
        # 添加阴影
        effect = QGraphicsDropShadowEffect(self)
        effect.setBlurRadius(30)
        effect.setOffset(0, 0)
        effect.setColor(Qt.gray)
        self.setGraphicsEffect(effect)
        # 连接器
        self.btnmin.clicked.connect(lambda: self.showMinimized())
        self.btn_cancel.clicked.connect(lambda: self.close())
        self.btn_editconfig.clicked.connect(self.setConfig)
        self.btn_cleanplain.clicked.connect(self.clearTEXT)
        self.btn_wherecookie.clicked.connect(self.forHelp)
        self.btn_testProxy.clicked.connect(self.testProxy)
        self.btn_huseProxy.clicked.connect(self.ProxyHelp)
        self.cb_useAuth.clicked.connect(self.inUseAuth)

    # ###################### RW Part ##########################
    # 鼠标点击事件产生
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.Move = True
            if self.graphicsEffect():
                self.graphicsEffect().setEnabled(False)
            self.m_Position = event.globalPosition().toPoint() - self.pos()
            event.accept()

    # 鼠标移动事件
    def mouseMoveEvent(self, QMouseEvent):
        if Qt.LeftButton and self.Move:
            self.move(QMouseEvent.globalPosition().toPoint() - self.m_Position)
            QMouseEvent.accept()

    # 鼠标释放事件
    def mouseReleaseEvent(self, QMouseEvent):
        if self.graphicsEffect():
            self.graphicsEffect().setEnabled(True)
        self.Move = False

    # 定义关闭事件
    def closeEvent(self, QCloseEvent):
        if self.ts is not None and self.ts.isRunning():
            self._closing = True
            self.btn_testProxy.setEnabled(False)
            QCloseEvent.ignore()
            return
        self._signal.emit({"code": 0})
        QCloseEvent.accept()

    # ###################### BS Part ##########################
    # 测试代理函数
    def testProxy(self):
        if self._closing or self.ts is not None:
            return
        proxy_url = self.lineEdit.text()
        proxy_temp = {'http': proxy_url, 'https': proxy_url, }
        auth_tmp = None
        if self.cb_useAuth.isChecked():
            auth_tmp = {
                'usr': self.le_AuthUsr.text(),
                'pwd': self.le_AuthPwd.text()
            }
        self.ts = checkProxy(proxy_temp, auth_tmp)
        self.ts.setParent(self)
        self.lineEdit.setEnabled(False)
        self.btn_testProxy.setEnabled(False)
        self.btn_testProxy.setText("正在检测")
        self.ts._feedback.connect(self.proxy_catch)
        self.ts.finished.connect(self._proxy_finished)
        self.ts.finished.connect(self.ts.deleteLater)
        self.ts.start()

    # 确定设置函数
    def setConfig(self):
        candidate = deepcopy(self.ins_dict)
        candidate["cookie"] = self.edit_cookies.toPlainText()
        candidate["useProxy"] = self.cb_useProxy.isChecked()
        proxy_url = self.lineEdit.text()
        candidate["Proxy"] = {'http': proxy_url, 'https': proxy_url, }
        candidate["dl_err"] = self.dl_err.value()
        candidate["chunk_size"] = self.chunk_size.value()
        candidate["ProxyAuth"]["inuse"] = self.cb_useAuth.isChecked()
        candidate["ProxyAuth"]["usr"] = self.le_AuthUsr.text()
        candidate["ProxyAuth"]["pwd"] = self.le_AuthPwd.text()
        self._signal.emit({"code": 1, "indict": candidate})
        self.close()

    # 清空编辑框
    def clearTEXT(self):
        self.edit_cookies.clear()

    # 帮助按钮
    def forHelp(self):
        webbrowser.open("https://jimmyliang-lzm.github.io/2021/10/06/Get_bilibili_cookie/")

    # 代理帮助按钮
    def ProxyHelp(self):
        webbrowser.open("https://jimmyliang-lzm.github.io/2021/10/07/bilid_GUI_help/#3-5-“僅限港澳台地區”视频下载")

    # 使用代理检查框按下事件
    def inUseAuth(self):
        if self.cb_useAuth.isChecked():
            self.le_AuthUsr.setEnabled(True)
            self.le_AuthPwd.setEnabled(True)
        else:
            self.le_AuthUsr.setEnabled(False)
            self.le_AuthPwd.setEnabled(False)

    # ########################## 槽函数 ################################
    # 代理地址测试线程槽函数
    def proxy_catch(self, in_dict):
        if self._closing:
            return
        if in_dict["code"] == 1:
            text_temp = "测试状态：成功 地区：" + in_dict["area"] + " IP:" + in_dict["ip"]
            self.lineEdit_test.setText(text_temp)
        else:
            self.lineEdit_test.setText("测试状态：连接失败")

    def _proxy_finished(self):
        if self._closing:
            self.ts = None
            self.close()
            return
        self.lineEdit.setEnabled(True)
        self.btn_testProxy.setText("测试地址")
        self.btn_testProxy.setEnabled(True)
        self.ts = None
