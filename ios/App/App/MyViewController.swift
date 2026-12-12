import UIKit
import Capacitor

class MyViewController: CAPBridgeViewController {
    override open func capacitorDidLoad() {
        bridge?.registerPluginInstance(DeliveryActivityPlugin())
        // Capacitor 8 não expõe allowsBackForwardNavigationGestures no config.
        // O padrão do WKWebView já é false; fixamos aqui para o gesto nativo
        // de voltar não disputar a borda esquerda com o menu.
        webView?.allowsBackForwardNavigationGestures = false
    }

    override open func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        webView?.allowsBackForwardNavigationGestures = false
    }
}
