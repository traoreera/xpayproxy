from xcore.sdk import AutoDispatchMixin

class IPCCommands(AutoDispatchMixin):
    """
    IPC actions for the xpayproxy plugin.
    Inheriting class must provide self._db and self.xpay.
    """
    # Exposez vos actions @action("xpayproxy.xxx") ici
    pass
