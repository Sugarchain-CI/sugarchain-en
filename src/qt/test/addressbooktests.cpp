// Copyright (c) 2017-present The Bitcoin Core developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#include <qt/test/addressbooktests.h>
#include <qt/test/util.h>
#include <test/util/setup_common.h>

#include <interfaces/chain.h>
#include <interfaces/node.h>
#include <qt/addressbookpage.h>
#include <qt/clientmodel.h>
#include <qt/editaddressdialog.h>
#include <qt/guiutil.h>
#include <qt/optionsmodel.h>
#include <qt/platformstyle.h>
#include <qt/qvalidatedlineedit.h>
#include <qt/signverifymessagedialog.h>
#include <qt/walletmodel.h>

#include <key.h>
#include <key_io.h>
#include <wallet/wallet.h>
#include <wallet/test/util.h>
#include <walletinitinterface.h>

#include <chrono>

#include <QApplication>
#include <QKeySequence>
#include <QLineEdit>
#include <QMessageBox>
#include <QPushButton>
#include <QTableView>
#include <QTest>
#include <QTimer>

using wallet::AddWallet;
using wallet::CWallet;
using wallet::CreateMockableWalletDatabase;
using wallet::RemoveWallet;
using wallet::WALLET_FLAG_DESCRIPTORS;
using wallet::WalletContext;

namespace
{

/**
 * Fill the edit address dialog box with data, submit it, and ensure that
 * the resulting message meets expectations.
 */
void EditAddressAndSubmit(
        EditAddressDialog* dialog,
        const QString& label, const QString& address, QString expected_msg)
{
    QString warning_text;

    dialog->findChild<QLineEdit*>("labelEdit")->setText(label);
    dialog->findChild<QValidatedLineEdit*>("addressEdit")->setText(address);

    ConfirmMessage(&warning_text, 5ms);
    dialog->accept();
    QCOMPARE(warning_text, expected_msg);
}

/**
 * Test adding various send addresses to the address book.
 *
 * There are three cases tested:
 *
 *   - new_address: a new address which should add as a send address successfully.
 *   - existing_s_address: an existing sending address which won't add successfully.
 *   - existing_r_address: an existing receiving address which won't add successfully.
 *
 * In each case, verify the resulting state of the address book and optionally
 * the warning message presented to the user.
 */
void TestAddAddressesToSendBook(interfaces::Node& node)
{
    TestChain100Setup test;
    auto wallet_loader = interfaces::MakeWalletLoader(*test.m_node.chain, *Assert(test.m_node.args));
    test.m_node.wallet_loader = wallet_loader.get();
    node.setContext(&test.m_node);
    const std::shared_ptr<CWallet> wallet = std::make_shared<CWallet>(node.context()->chain.get(), "", CreateMockableWalletDatabase());
    wallet->SetWalletFlag(WALLET_FLAG_DESCRIPTORS);
    {
        LOCK(wallet->cs_wallet);
        wallet->SetupDescriptorScriptPubKeyMans();
    }

    auto build_address{[]() {
        const WitnessV0KeyHash dest{GenerateRandomKey().GetPubKey()};
        return std::make_pair(dest, QString::fromStdString(EncodeDestination(dest)));
    }};

    CTxDestination r_key_dest, s_key_dest;

    // Add a preexisting "receive" entry in the address book.
    QString preexisting_r_address;
    QString r_label("already here (r)");

    // Add a preexisting "send" entry in the address book.
    QString preexisting_s_address;
    QString s_label("already here (s)");

    // Define a new address (which should add to the address book successfully).
    QString new_address_a;
    QString new_address_b;

    std::tie(r_key_dest, preexisting_r_address) = build_address();
    std::tie(s_key_dest, preexisting_s_address) = build_address();
    std::tie(std::ignore, new_address_a) = build_address();
    std::tie(std::ignore, new_address_b) = build_address();

    {
        LOCK(wallet->cs_wallet);
        wallet->SetAddressBook(r_key_dest, r_label.toStdString(), wallet::AddressPurpose::RECEIVE);
        wallet->SetAddressBook(s_key_dest, s_label.toStdString(), wallet::AddressPurpose::SEND);
    }

    auto check_addbook_size = [&wallet](int expected_size) {
        LOCK(wallet->cs_wallet);
        QCOMPARE(static_cast<int>(wallet->m_address_book.size()), expected_size);
    };

    // We should start with the two addresses we added earlier and nothing else.
    check_addbook_size(2);

    // Initialize relevant QT models.
    std::unique_ptr<const PlatformStyle> platformStyle(PlatformStyle::instantiate("other"));
    OptionsModel optionsModel(node);
    bilingual_str error;
    QVERIFY(optionsModel.Init(error));
    ClientModel clientModel(node, &optionsModel);
    WalletContext& context = *node.walletLoader().context();
    AddWallet(context, wallet);
    WalletModel walletModel(interfaces::MakeWallet(context, wallet), clientModel, platformStyle.get());
    RemoveWallet(context, wallet, /* load_on_start= */ std::nullopt);
    EditAddressDialog editAddressDialog(EditAddressDialog::NewSendingAddress);
    editAddressDialog.setModel(walletModel.getAddressTableModel());

    AddressBookPage address_book{platformStyle.get(), AddressBookPage::ForEditing, AddressBookPage::SendingTab};
    address_book.setModel(walletModel.getAddressTableModel());
    auto table_view = address_book.findChild<QTableView*>("tableView");
    QCOMPARE(table_view->model()->rowCount(), 1);

    EditAddressAndSubmit(
        &editAddressDialog, QString("uhoh"), preexisting_r_address,
        QString(
            "Address \"%1\" already exists as a receiving address with label "
            "\"%2\" and so cannot be added as a sending address."
            ).arg(preexisting_r_address).arg(r_label));
    check_addbook_size(2);
    QCOMPARE(table_view->model()->rowCount(), 1);

    EditAddressAndSubmit(
        &editAddressDialog, QString("uhoh, different"), preexisting_s_address,
        QString(
            "The entered address \"%1\" is already in the address book with "
            "label \"%2\"."
            ).arg(preexisting_s_address).arg(s_label));
    check_addbook_size(2);
    QCOMPARE(table_view->model()->rowCount(), 1);

    // Submit a new address which should add successfully - we expect the
    // warning message to be blank.
    EditAddressAndSubmit(
        &editAddressDialog, QString("io - new A"), new_address_a, QString(""));
    check_addbook_size(3);
    QCOMPARE(table_view->model()->rowCount(), 2);

    EditAddressAndSubmit(
        &editAddressDialog, QString("io - new B"), new_address_b, QString(""));
    check_addbook_size(4);
    QCOMPARE(table_view->model()->rowCount(), 3);

    auto search_line = address_book.findChild<QLineEdit*>("searchLineEdit");

    search_line->setText(r_label);
    QCOMPARE(table_view->model()->rowCount(), 0);

    search_line->setText(s_label);
    QCOMPARE(table_view->model()->rowCount(), 1);

    search_line->setText("io");
    QCOMPARE(table_view->model()->rowCount(), 2);

    // Check wildcard "?".
    search_line->setText("io?new");
    QCOMPARE(table_view->model()->rowCount(), 0);
    search_line->setText("io???new");
    QCOMPARE(table_view->model()->rowCount(), 2);

    // Check wildcard "*".
    search_line->setText("io*new");
    QCOMPARE(table_view->model()->rowCount(), 2);
    search_line->setText("*");
    QCOMPARE(table_view->model()->rowCount(), 3);

    search_line->setText(preexisting_r_address);
    QCOMPARE(table_view->model()->rowCount(), 0);

    search_line->setText(preexisting_s_address);
    QCOMPARE(table_view->model()->rowCount(), 1);

    search_line->setText(new_address_a);
    QCOMPARE(table_view->model()->rowCount(), 1);

    search_line->setText(new_address_b);
    QCOMPARE(table_view->model()->rowCount(), 1);

    search_line->setText("");
    QCOMPARE(table_view->model()->rowCount(), 3);
}


/**
 * Open an address picker with Alt+A or a click, record how many rows it
 * lists, and close it. Return -1 if no picker opened and -2 if the dialog
 * could not be activated for the shortcut.
 */
int OpenAndCountPicker(SignVerifyMessageDialog& dialog, QPushButton* button, bool use_shortcut)
{
    int rows{-1};
    QTimer timer;
    QObject::connect(&timer, &QTimer::timeout, [&]() {
        for (QWidget* widget : QApplication::topLevelWidgets()) {
            auto* picker = qobject_cast<AddressBookPage*>(widget);
            if (picker && picker->isVisible()) {
                rows = picker->findChild<QTableView*>("tableView")->model()->rowCount();
                timer.stop();
                picker->reject();
                return;
            }
        }
    });
    timer.start(20);
    if (use_shortcut) {
        // Closing a modal picker does not reactivate the dialog on every
        // platform plugin, and window shortcuts need an active window.
        dialog.activateWindow();
        if (!QTest::qWaitForWindowActive(&dialog)) {
            // The minimal platform plugin on Windows does not deliver window
            // system events, so activation never arrives. Make the dialog the
            // active window directly; the key press is still a real one.
            QT_WARNING_PUSH
            QT_WARNING_DISABLE_DEPRECATED
            QApplication::setActiveWindow(&dialog);
            QT_WARNING_POP
        }
        if (!dialog.isActiveWindow()) return -2;
        QTest::keyClick(&dialog, Qt::Key_A, Qt::AltModifier);
    } else {
        button->click();
    }
    // A shortcut clicks the button after a short animation.
    for (int i = 0; i < 50 && rows < 0; ++i) QTest::qWait(20);
    timer.stop();
    return rows;
}

/**
 * Test the Sign and Verify message address pickers.
 *
 *   - Alt+A is not shared with a mnemonic of the Clear All buttons, so it
 *     opens the pickers.
 *   - The Sign picker lists only P2PKH receiving addresses, and opening it
 *     keeps the shared address model, so that address book windows that are
 *     already open still show later changes.
 */
void TestSignVerifyAddressPickers(interfaces::Node& node)
{
    const QKeySequence alt_a{Qt::ALT | Qt::Key_A};
#ifdef Q_OS_MACOS
    // Qt does not register mnemonics on macOS, so no label conflicts with
    // Alt+A there and the label is kept as it is.
    QVERIFY(QKeySequence::mnemonic("Clear &All").isEmpty());
    QCOMPARE(GUIUtil::RemoveConflictingMnemonic("Clear &All", alt_a), QString{"Clear &All"});
#else
    QCOMPARE(GUIUtil::RemoveConflictingMnemonic("Clear &All", alt_a), QString{"Clear All"});
    QCOMPARE(GUIUtil::RemoveConflictingMnemonic("Clear &all", alt_a), QString{"Clear all"});
    QCOMPARE(GUIUtil::RemoveConflictingMnemonic(QString::fromUtf8("모두 지우기(&A)"), alt_a), QString::fromUtf8("모두 지우기"));
    QCOMPARE(GUIUtil::RemoveConflictingMnemonic("Clear (&A)", alt_a), QString{"Clear"});
    QCOMPARE(GUIUtil::RemoveConflictingMnemonic("R&&D &All", alt_a), QString{"R&&D All"});
    QCOMPARE(GUIUtil::RemoveConflictingMnemonic(QString::fromUtf8("Alles &Zurücksetzen"), alt_a), QString::fromUtf8("Alles &Zurücksetzen"));
#endif
    QCOMPARE(GUIUtil::RemoveConflictingMnemonic("Clear &All", QKeySequence{Qt::ALT | Qt::Key_L}), QString{"Clear &All"});

    TestChain100Setup test;
    auto wallet_loader = interfaces::MakeWalletLoader(*test.m_node.chain, *Assert(test.m_node.args));
    test.m_node.wallet_loader = wallet_loader.get();
    node.setContext(&test.m_node);
    const std::shared_ptr<CWallet> wallet = std::make_shared<CWallet>(node.context()->chain.get(), "", CreateMockableWalletDatabase());
    wallet->SetWalletFlag(WALLET_FLAG_DESCRIPTORS);
    {
        LOCK(wallet->cs_wallet);
        wallet->SetupDescriptorScriptPubKeyMans();
        wallet->SetAddressBook(PKHash{GenerateRandomKey().GetPubKey()}, "legacy receive", wallet::AddressPurpose::RECEIVE);
        wallet->SetAddressBook(WitnessV0KeyHash{GenerateRandomKey().GetPubKey()}, "segwit receive", wallet::AddressPurpose::RECEIVE);
        wallet->SetAddressBook(WitnessV0KeyHash{GenerateRandomKey().GetPubKey()}, "contact", wallet::AddressPurpose::SEND);
    }

    std::unique_ptr<const PlatformStyle> platformStyle(PlatformStyle::instantiate("other"));
    OptionsModel optionsModel(node);
    bilingual_str error;
    QVERIFY(optionsModel.Init(error));
    ClientModel clientModel(node, &optionsModel);
    WalletContext& context = *node.walletLoader().context();
    AddWallet(context, wallet);
    WalletModel walletModel(interfaces::MakeWallet(context, wallet), clientModel, platformStyle.get());
    RemoveWallet(context, wallet, /* load_on_start= */ std::nullopt);
    AddressTableModel* const shared_model{walletModel.getAddressTableModel()};

    // A persistent "Sending addresses" window.
    AddressBookPage sending{platformStyle.get(), AddressBookPage::ForEditing, AddressBookPage::SendingTab};
    sending.setModel(shared_model);
    QTableView* sending_view{sending.findChild<QTableView*>("tableView")};
    QCOMPARE(sending_view->model()->rowCount(), 1);

    SignVerifyMessageDialog dialog{platformStyle.get(), nullptr};
    dialog.setModel(&walletModel);
    auto* picker_sm{dialog.findChild<QPushButton*>("addressBookButton_SM")};
    auto* picker_vm{dialog.findChild<QPushButton*>("addressBookButton_VM")};
    QCOMPARE(picker_sm->shortcut(), alt_a);
    QCOMPARE(picker_vm->shortcut(), alt_a);
    QVERIFY(QKeySequence::mnemonic(dialog.findChild<QPushButton*>("clearButton_SM")->text()) != alt_a);
    QVERIFY(QKeySequence::mnemonic(dialog.findChild<QPushButton*>("clearButton_VM")->text()) != alt_a);

    // The Sign picker lists the P2PKH receiving address only.
    QCOMPARE(OpenAndCountPicker(dialog, picker_sm, /*use_shortcut=*/false), 1);
    QCOMPARE(walletModel.getAddressTableModel(), shared_model);

    // A contact added afterwards reaches the window that was already open
    // and the Verify picker.
    EditAddressDialog edit_dialog(EditAddressDialog::NewSendingAddress);
    edit_dialog.setModel(walletModel.getAddressTableModel());
    const QString new_contact{QString::fromStdString(EncodeDestination(WitnessV0KeyHash{GenerateRandomKey().GetPubKey()}))};
    EditAddressAndSubmit(&edit_dialog, "new contact", new_contact, "");
    QCOMPARE(sending_view->model()->rowCount(), 2);
    QCOMPARE(OpenAndCountPicker(dialog, picker_vm, /*use_shortcut=*/false), 2);

    // Alt+A opens the picker of the current tab.
    dialog.show();
    dialog.showTab_SM(true);
    QCOMPARE(OpenAndCountPicker(dialog, picker_sm, /*use_shortcut=*/true), 1);
    dialog.showTab_VM(true);
    QCOMPARE(OpenAndCountPicker(dialog, picker_vm, /*use_shortcut=*/true), 2);
    dialog.hide();
}

} // namespace

void AddressBookTests::addressBookTests()
{
#ifdef Q_OS_MACOS
    if (QApplication::platformName() == "minimal") {
        // Disable for mac on "minimal" platform to avoid crashes inside the Qt
        // framework when it tries to look up unimplemented cocoa functions,
        // and fails to handle returned nulls
        // (https://bugreports.qt.io/browse/QTBUG-49686).
        qWarning() << "Skipping AddressBookTests on mac build with 'minimal' platform set due to Qt bugs. To run AppTests, invoke "
                      "with 'QT_QPA_PLATFORM=cocoa test_bitcoin-qt' on mac, or else use a linux or windows build.";
        return;
    }
#endif
    TestAddAddressesToSendBook(m_node);
    TestSignVerifyAddressPickers(m_node);
}
